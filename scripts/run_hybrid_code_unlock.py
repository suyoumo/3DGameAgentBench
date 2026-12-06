#!/usr/bin/env python3
"""Unlock Pass A: Hybrid Static-Code + Captured-Runtime Dual-xhigh Verifier.

Targets `all_5_unknown` (or any remaining UNKNOWN) atoms that carry `code` in
`evidence_kinds` (or check export contracts / removed entities / WebAudio synthesis /
static formulas), pairing the full filtered game source with already-captured runtime
evidence packs from `route_a_v3` — zero Chromium overhead, 100% API concurrency.

Strict fail-closed accuracy invariants:
  - Both `PASS` and `FAIL` require `precondition_verified=true`.
  - `FAIL` strictly requires unanimous agreement from the initial 2 `xhigh` slots
    with `confidence="high"`.
  - If an atom requires live runtime/visual/physics proof that is NOT present in the
    attached runtime evidence (i.e. source code alone is insufficient by the atom's
    own wording), the judge MUST answer `unknown`.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "runtime_module"))
sys.path.insert(0, str(ROOT / "authoring_module"))

from app.services.lean_assertion.cartographer import (
    LOADED_EVALUATOR_SHA256,
    _file_sha256,
    _norm_conf,
    _prepare_clean_source,
    _safe,
    format_scenario_timeline_for_judge,
    make_openai_llm_caller,
    select_strided_shots,
)
from app.services.lean_assertion.run_discovery import (
    discover_model_entries,
    inject_model_entries,
    load_decided_atoms_from_dirs,
)

HYBRID_CODE_SYSTEM = """You are an independent, rigorous 3D browser game evaluator performing a
HYBRID STATIC-CODE + RUNTIME-EVIDENCE verification.

You are given:
1. The game's filtered source code (`index.html`, with line numbers).
2. Optional host-recorded runtime evidence excerpts already captured in headless Chromium.
3. A batch of evaluation atoms (`when` / `do` / `check` / `expect` / `evidence_kinds`).

STRICT FAIL-CLOSED ACCURACY RULES:
1. FIRST decide whether each atom can be CONCLUSIVELY verified from the provided source code
   AND/OR attached runtime evidence (`precondition_verified: true | false`):
   - **VALID for source-code verification (`precondition_verified: true`)**:
     * Removal / absence checks ("已移除", "不再暴露", "no longer exists", "removed") where you
       verify across the entire source code whether the entity/key/handler/field is absent or still present.
     * Exact constants, tables, formulas, spawn coordinates, state export schema keys, read-only
       export isolation, WebAudio synthesis sources (oscillator/buffer vs external file), seeded RNG,
       or explicit logic/state transitions clearly defined in source AND consistent with runtime evidence.
     * Any runtime behavior that IS clearly demonstrated in the attached runtime evidence excerpts.
   - **MUST BE `precondition_verified: false` and `"answer": "unknown"`**:
     * Atoms that explicitly forbid code-only judgment (e.g. "不能只看代码", "不能只让字段符合",
       "必须通过实际运行时位移/像素/画面验证") when the attached runtime evidence does NOT actually
       contain the required runtime measurement or screenshot!
     * Pure visual/rendering/clipping/aesthetic/animation smoothness checks that require inspecting
       rendered pixels not present here.
     * Complex emergent runtime behaviors (e.g. multi-stage playthrough outcome, AI combat performance,
       actual 3D collision clipping) that cannot be proven solely by reading code snippets.
2. POLARITY RULE & CHECKPOINT NOTATION:
   - If the requirement says something must NOT exist / was REMOVED, `"yes"` (PASS) means the
     forbidden thing is genuinely ABSENT; `"no"` (FAIL) means the forbidden thing IS STILL PRESENT.
   - Labels like `C1–C10`, `C4起`, or `cp1–cp10` in atom text refer to **benchmark build rounds**
     (the evaluated artifact is the final build round `cpN`), NOT in-game ends, waves, or levels.
3. Answer `"yes"` (PASS) ONLY when `precondition_verified` is `true` and source/runtime evidence
   UNAMBIGUOUSLY proves the requirement is satisfied (cite exact line numbers / identifiers / values).
4. Answer `"no"` (FAIL) ONLY when `precondition_verified` is `true` and source/runtime evidence
   UNAMBIGUOUSLY proves the game violates the requirement as written (cite exact line numbers / code).
5. When in doubt, or if the relevant code might have been truncated/omitted, answer `"unknown"`. NEVER guess.

Reply with ONE valid JSON object ONLY:
{
  "results": {
    "<atom_id>": {
      "precondition_verified": true | false,
      "evidence_complete": true | false,
      "answer": "yes" | "no" | "unknown",
      "evidence": "concise sentence citing exact line numbers, identifiers, or runtime values",
      "missing": "what is missing if unknown (empty string when yes/no)",
      "confidence": "high" | "medium" | "low"
    }
  }
}
(Note: set `precondition_verified: false` ONLY when the requirement cannot be evaluated because the required precondition/live-runtime proof is absent; if source/runtime establishes the precondition or full-file scan receipt applies, but excerpt truncation or framing ambiguity prevents certainty, set `precondition_verified: true`, `evidence_complete: false`, and `answer: "unknown"`.)"""


def _load_runtime_context_for_atoms(
    route_a_task_dirs: list[Path],
    atom_ids: list[str],
    *,
    max_scenarios: int = 6,
    max_chars: int = 20000,
    max_shots: int = 6,
) -> tuple[str, list[Path], str]:
    """Gather runtime evidence excerpts and verified PNG screenshots across Route A dirs (e.g. v5 + v3)."""
    want = set(atom_ids)
    chunks: list[str] = []
    shot_records: list[dict[str, Any]] = []
    seen_packs: set[str] = set()
    for task_dir in route_a_task_dirs:
        sc_dir = task_dir / "scenarios"
        if not sc_dir.is_dir():
            continue
        tag = task_dir.parent.parent.name
        for p in sorted(sc_dir.glob("*/evidence_pack.json")):
            if len(chunks) >= max_scenarios:
                break
            try:
                pk = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not (want & set(pk.get("atom_ids") or [])):
                continue
            key = f"{tag}:{pk.get('scenario_id')}"
            if key in seen_packs:
                continue
            seen_packs.add(key)
            tl = format_scenario_timeline_for_judge(pk, max_chars=5500, max_probe_chars=1600, max_state_chars=1200)
            chunks.append(f"--- [{tag}] Scenario {pk.get('scenario_id')} ---\n{tl}")
            shots_dir = p.parent / "shots"
            if shots_dir.is_dir():
                picked = select_strided_shots(pk.get("shots") or [], limit=3, allowed_dir=shots_dir)
                shot_records.extend(picked)
    # Deduplicate and cap verified screenshots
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


def _extract_targeted_source_blocks(entry_path: Path, atoms: list[dict[str, Any]], max_chars: int = 62000) -> str:
    """Combine clean filtered source with targeted keyword hits and a host full-file scan receipt."""
    base = _prepare_clean_source(entry_path, max_chars=46000)
    raw = entry_path.read_text(encoding="utf-8", errors="ignore")
    full_bytes = len(raw.encode("utf-8", errors="ignore"))
    truncated = "<MIDDLE TRUNCATED>" in base or len(raw) > len(base)
    lines = raw.splitlines()
    # Extract ASCII identifiers (len>=4) mentioned in atom check/expect/when/do
    kws: set[str] = set()
    stop = {"true", "false", "null", "state", "mode", "phase", "code", "event", "game", "text", "check", "when", "expect", "must", "with", "from", "that", "this", "into", "after", "before"}
    for it in atoms:
        a = it.get("atom") or {}
        blob = " ".join(str(a.get(k) or "") for k in ("when", "do", "check", "expect"))
        for tok in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", blob):
            if tok.lower() not in stop:
                kws.add(tok)
    if not kws:
        return base
    sorted_kws = sorted(kws)[:40]
    kw_counts: dict[str, int] = {}
    for kw in sorted_kws:
        kw_counts[kw] = len(re.findall(re.escape(kw), raw, re.I))
    receipt_lines = [
        f"full_file_bytes={full_bytes}, total_lines={len(lines)}, base_excerpt_truncated={truncated}",
        "exact_full_file_keyword_counts: " + json.dumps(kw_counts, ensure_ascii=False),
    ]
    extra_idx: set[int] = set()
    pat = re.compile("|".join(re.escape(k) for k in sorted_kws), re.I)
    for i, ln in enumerate(lines):
        if pat.search(ln):
            for j in range(max(0, i - 1), min(len(lines), i + 2)):
                extra_idx.add(j)
            if len(extra_idx) > 280:
                break
    extra = "\n".join(f"{i+1}: {lines[i].rstrip()[:220]}" for i in sorted(extra_idx) if lines[i].strip())
    combined = (
        base
        + "\n\n=== HOST FULL-FILE KEYWORD SCAN RECEIPT (100% OF INDEX.HTML) ===\n"
        + "\n".join(receipt_lines)
        + ("\n\n=== TARGETED KEYWORD MATCHES IN FULL SOURCE ===\n" + extra if extra else "")
    )
    return combined[:max_chars]


async def judge_hybrid_batch(
    model_name: str,
    tid: str,
    batch_atoms: list[dict[str, Any]],
    entry_path: Path,
    route_a_roots: list[Path],
    out_root: Path,
    call_llm,
    *,
    judge_effort: str = "xhigh",
    force: bool = False,
) -> dict[str, str]:
    todo = []
    done_status: dict[str, str] = {}
    for it in batch_atoms:
        aid = it["atom_id"]
        rf = out_root / model_name / tid / _safe(aid) / "result.json"
        if rf.is_file() and not force:
            try:
                done_status[aid] = json.loads(rf.read_text(encoding="utf-8")).get("status", "UNKNOWN")
                continue
            except Exception:
                pass
        todo.append(it)
    if not todo:
        return done_status

    src_txt = _extract_targeted_source_blocks(entry_path, todo)
    src_sha256 = _file_sha256(entry_path) if entry_path.is_file() else ""
    task_dirs: list[Path] = []
    for r in route_a_roots:
        for cand in (r / model_name / tid, r / _safe(model_name) / _safe(tid)):
            if cand not in task_dirs:
                task_dirs.append(cand)
    rt_txt, shot_paths, shot_manifest = _load_runtime_context_for_atoms(task_dirs, [it["atom_id"] for it in todo])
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
    }

    def _build_prompt(sub: list[dict[str, Any]]) -> str:
        ablock = "\n".join(
            f'- "{it["atom_id"]}" | bucket={it["bucket"]} | evidence_kinds={it.get("evidence_kinds")} | '
            f'when={str(it["atom"].get("when") or "")[:180]} | do={str(it["atom"].get("do") or "")[:180]} | '
            f'check={str(it["atom"].get("check") or it["atom"].get("text") or "")[:260]} | '
            f'expect={str(it["atom"].get("expect") or "")[:320]}'
            for it in sub
        )
        return (
            f"Task: {tid} ({todo[0].get('title', '')}) | Model: {model_name}\n"
            f"Attached screenshots ({len(use_imgs)} verified): {manifest_line}\n\n"
            f"=== GAME SOURCE ({entry_path.name}) ===\n{src_txt}\n\n"
            + (f"=== CAPTURED RUNTIME EVIDENCE EXCERPTS ===\n{rt_txt}\n\n" if rt_txt else "")
            + f"=== ATOMS TO VERIFY ===\n{ablock}"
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
                    out[aid] = {"slot": slot_idx, "status": "UNKNOWN", "unknown_reason": "invalid_judge_answer", "reasoning": "missing row", "confidence": None, "precondition_verified": None}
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
                it["atom_id"]: {"slot": slot_idx, "status": "UNKNOWN", "unknown_reason": "judge_error", "reasoning": f"{type(exc).__name__}: {exc}"[:240], "confidence": None, "precondition_verified": None}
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
        if set(sts) == {"PASS", "UNKNOWN"} and not any(_is_hard_pv_blocker(s) for s in (s1, s2)):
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
    for it in todo:
        aid = it["atom_id"]
        if it.get("bucket") == "pure_visual" and not use_imgs:
            res = {"status": "UNKNOWN", "reason": "missing_visual_evidence", "reasoning": "host fail-closed gate: pure_visual atom requires verified screenshots", "slots": [s1_map[aid], s2_map[aid]], "agreed": False}
            rf = out_root / model_name / tid / _safe(aid) / "result.json"
            rf.parent.mkdir(parents=True, exist_ok=True)
            rec = {"task_id": tid, "model": model_name, "atom_id": aid, "parent_id": it["parent_id"], "bucket": it["bucket"], "check": (it["atom"].get("check") or it["atom"].get("text") or "").strip(), "hybrid_code_unlock_v1": True, "provenance": provenance_block, **res}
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
            slots = slots + [t]
            has_blocker = any(s.get("status") == "FAIL" or _is_hard_pv_blocker(s) for s in slots)
            if t["status"] == "PASS" and not has_blocker:
                ws = [s for s in slots if s["status"] == "PASS"]
                confs = [_norm_conf(s.get("confidence")) for s in ws]
                if len(ws) >= 2 and all(s.get("precondition_verified") is True for s in ws) and all(bool(str(s.get("reasoning") or "").strip()) for s in ws) and all(c in {"high", "medium"} for c in confs) and any(c == "high" for c in confs):
                    best = next((s for s in ws if _norm_conf(s.get("confidence")) == "high"), ws[0])
                    res = {"status": "PASS", "reason": None, "reasoning": best["reasoning"], "slots": slots, "agreed": True, "arbitrated": True}
                else:
                    res = {"status": "UNKNOWN", "reason": "repeat_disagreement", "reasoning": f"tie-break insufficient: {[s['status'] for s in slots]}", "slots": slots, "agreed": False}
            else:
                res = {"status": "UNKNOWN", "reason": "repeat_disagreement", "reasoning": f"tie-break blocked: {[s['status'] for s in slots]}", "slots": slots, "agreed": False}
        else:
            ur = "repeat_disagreement" if (set(psts) == {"PASS", "FAIL"} or (len({s for s in psts if s in {"PASS", "FAIL"}}) == 1 and "UNKNOWN" in psts)) else (slots[0].get("unknown_reason") or "insufficient_evidence")
            res = {"status": "UNKNOWN", "reason": ur, "reasoning": slots[0].get("reasoning") or "", "slots": slots, "agreed": False}

        rf = out_root / model_name / tid / _safe(aid) / "result.json"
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
    model = os.environ.get("JUDGE_MODEL", "").strip()
    if not base_url or not api_key or not model:
        raise SystemExit("JUDGE_BASE_URL, JUDGE_API_KEY, and JUDGE_MODEL env vars are required.")
    judge_effort = os.environ.get("JUDGE_REASONING_EFFORT", "xhigh").strip()

    call_llm = make_openai_llm_caller(
        base_url=base_url,
        api_key=api_key,
        model=model,
        api_concurrency=args.api_concurrency,
        max_rpm=args.max_rpm,
    )

    all_items = json.loads(Path(args.atoms_file).read_text(encoding="utf-8"))
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    if args.runs_dir:
        runs_root = Path(args.runs_dir)
        for m in models:
            entries = discover_model_entries(runs_root, model_name=m)
            injected = inject_model_entries(all_items, m, entries)
            print(f"[RUNS-DISCOVERY {m}] discovered {len(entries)} tasks, injected {injected} atom entries from {runs_root}", flush=True)
    by_key = {(it["task_id"], it["atom_id"]): it for it in all_items}
    matrix = json.loads(Path(args.matrix_file).read_text(encoding="utf-8")) if args.matrix_file else None
    tasks_filter = {t.strip() for t in args.tasks.split(",") if t.strip()}
    tiers_filter = {t.strip() for t in args.tiers.split(",") if t.strip()}
    subtiers_filter = {s.strip() for s in args.subtiers.split(",") if s.strip()}
    skip_dirs = [Path(d.strip()) for d in args.skip_decided_dirs.split(",") if d.strip()]
    out_root = Path(args.out_dir)
    route_a_roots: list[Path] = []
    if args.route_a_v5_dir:
        for d in args.route_a_v5_dir.split(","):
            d = d.strip()
            if d:
                route_a_roots.append(Path(d))
    if args.route_a_dir:
        route_a_roots.append(Path(args.route_a_dir))
    out_root.mkdir(parents=True, exist_ok=True)

    # Select target atoms: UNKNOWN for this model (optionally filtered by prior stage dirs / matrix)
    jobs: list[tuple[str, str, list[dict[str, Any]], Path]] = []
    for m in models:
        already_decided = load_decided_atoms_from_dirs(skip_dirs, m) if skip_dirs else set()
        by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if matrix is not None:
            for row in matrix:
                tid = row["task_id"]
                aid = row["atom_id"]
                if tasks_filter and tid not in tasks_filter:
                    continue
                if args.only_all5_unknown and row.get("subtier") != "all_5_unknown":
                    continue
                if tiers_filter and row.get("tier") not in tiers_filter:
                    continue
                if subtiers_filter and row.get("subtier") not in subtiers_filter:
                    continue
                verdicts = row.get("verdicts") or {}
                st = verdicts.get(m)
                if st is not None and st != "UNKNOWN":
                    continue
                if (tid, aid) in already_decided:
                    continue
                it = by_key.get((tid, aid))
                if not it:
                    continue
                evk = set(it.get("evidence_kinds") or [])
                if not args.include_non_code and args.code_only and "code" not in evk:
                    continue
                by_task[tid].append(it)
        else:
            for it in all_items:
                tid = it["task_id"]
                aid = it["atom_id"]
                if tasks_filter and tid not in tasks_filter:
                    continue
                if (tid, aid) in already_decided:
                    continue
                evk = set(it.get("evidence_kinds") or [])
                if not args.include_non_code and args.code_only and "code" not in evk:
                    continue
                by_task[tid].append(it)

        for tid in sorted(by_task):
            t_atoms = by_task[tid]
            entry_str = (t_atoms[0].get("models") or {}).get(m)
            if not entry_str or not Path(entry_str).is_file():
                continue
            entry_path = Path(entry_str)
            if not args.force:
                t_atoms = [
                    it for it in t_atoms
                    if not (out_root / m / tid / _safe(it["atom_id"]) / "result.json").is_file()
                ]
                if not t_atoms:
                    continue
            for i in range(0, len(t_atoms), args.batch_size):
                jobs.append((m, tid, t_atoms[i : i + args.batch_size], entry_path))

    print(
        f"[HYBRID-CODE] Queued {len(jobs)} batches ({sum(len(j[2]) for j in jobs)} atom-evals) "
        f"for models={models}, effort={judge_effort}, conc={args.api_concurrency}",
        flush=True,
    )
    t0 = time.monotonic()
    agg: Counter[str] = Counter()
    done_b = 0

    async def _run_job(m: str, tid: str, b_atoms: list[dict[str, Any]], ep: Path) -> None:
        nonlocal done_b
        st_map = await judge_hybrid_batch(
            m, tid, b_atoms, ep, route_a_roots, out_root, call_llm, judge_effort=judge_effort, force=args.force
        )
        c = Counter(st_map.values())
        agg.update(c)
        done_b += 1
        if done_b % 10 == 0 or done_b == len(jobs):
            print(
                f"[HYBRID-CODE {done_b}/{len(jobs)} {time.monotonic()-t0:.1f}s] {m} {tid} -> {dict(c)} | total={dict(agg)}",
                flush=True,
            )

    await asyncio.gather(*(_run_job(*j) for j in jobs))
    print(f"=== HYBRID-CODE DONE in {time.monotonic()-t0:.1f}s | {dict(agg)} ===", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--atoms-file", required=True)
    ap.add_argument("--matrix-file", default="", help="Optional matrix/manifest JSON; omit to target all atoms in --atoms-file")
    ap.add_argument("--runs-dir", default="", help="Optional directory containing new model run artifacts")
    ap.add_argument("--skip-decided-dirs", default="", help="Optional comma-separated Stage 1 dirs whose PASS/FAIL atoms will be skipped")
    ap.add_argument("--route-a-dir", default="", help="Optional fallback Route A dir for captured runtime evidence")
    ap.add_argument("--route-a-v5-dir", default="", help="Optional Route A v5 dir(s) checked ahead of --route-a-dir")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--models", required=True)
    ap.add_argument("--tasks", default="")
    ap.add_argument("--tiers", default="", help="Optional comma-separated tier filter (e.g. core_hard)")
    ap.add_argument("--subtiers", default="", help="Optional comma-separated subtier filter")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--api-concurrency", type=int, default=12)
    ap.add_argument("--max-rpm", type=float, default=0.0)
    ap.add_argument("--only-all5-unknown", action="store_true")
    ap.add_argument("--code-only", action="store_true", default=True)
    ap.add_argument("--include-non-code", action="store_true", help="Include non-code-tagged UNKNOWN atoms using source + captured runtime/screenshots")
    ap.add_argument("--force", action="store_true")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
