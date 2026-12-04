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
    _norm_conf,
    _prepare_clean_source,
    _safe,
    format_scenario_timeline_for_judge,
    make_openai_llm_caller,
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
2. POLARITY RULE FOR NEGATIVE/ABSENCE REQUIREMENTS:
   - If the requirement says something must NOT exist / was REMOVED, `"yes"` (PASS) means the
     forbidden thing is genuinely ABSENT; `"no"` (FAIL) means the forbidden thing IS STILL PRESENT.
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
      "answer": "yes" | "no" | "unknown",
      "evidence": "concise sentence citing exact line numbers, identifiers, or runtime values",
      "missing": "what is missing if unknown (empty string when yes/no)",
      "confidence": "high" | "medium" | "low"
    }
  }
}"""


def _load_runtime_context_for_atoms(route_a_task_dir: Path, atom_ids: list[str]) -> str:
    """Gather compact runtime evidence excerpts for any scenario covering `atom_ids`."""
    sc_dir = route_a_task_dir / "scenarios"
    if not sc_dir.is_dir():
        return ""
    want = set(atom_ids)
    chunks: list[str] = []
    for p in sorted(sc_dir.glob("*/evidence_pack.json")):
        try:
            pk = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not (want & set(pk.get("atom_ids") or [])):
            continue
        tl = format_scenario_timeline_for_judge(pk, max_chars=4500, max_probe_chars=1200, max_state_chars=800)
        chunks.append(f"--- Scenario {pk.get('scenario_id')} ---\n{tl}")
        if len(chunks) >= 3:
            break
    return "\n\n".join(chunks)[:12000]


def _extract_targeted_source_blocks(entry_path: Path, atoms: list[dict[str, Any]], max_chars: int = 58000) -> str:
    """Combine clean filtered source with targeted keyword hits from the batch's atoms."""
    base = _prepare_clean_source(entry_path, max_chars=46000)
    raw = entry_path.read_text(encoding="utf-8", errors="ignore")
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
    extra_idx: set[int] = set()
    pat = re.compile("|".join(re.escape(k) for k in sorted(kws)[:40]), re.I)
    for i, ln in enumerate(lines):
        if pat.search(ln):
            for j in range(max(0, i - 1), min(len(lines), i + 2)):
                extra_idx.add(j)
            if len(extra_idx) > 260:
                break
    if not extra_idx:
        return base
    extra = "\n".join(f"{i+1}: {lines[i].rstrip()[:220]}" for i in sorted(extra_idx) if lines[i].strip())
    combined = base + "\n\n=== TARGETED KEYWORD MATCHES IN FULL SOURCE ===\n" + extra
    return combined[:max_chars]


async def judge_hybrid_batch(
    model_name: str,
    tid: str,
    batch_atoms: list[dict[str, Any]],
    entry_path: Path,
    route_a_root: Path,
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
    rt_txt = _load_runtime_context_for_atoms(route_a_root / model_name / tid, [it["atom_id"] for it in todo])

    def _build_prompt(sub: list[dict[str, Any]]) -> str:
        ablock = "\n".join(
            f'- "{it["atom_id"]}" | bucket={it["bucket"]} | evidence_kinds={it.get("evidence_kinds")} | '
            f'when={str(it["atom"].get("when") or "")[:180]} | do={str(it["atom"].get("do") or "")[:180]} | '
            f'check={str(it["atom"].get("check") or it["atom"].get("text") or "")[:260]} | '
            f'expect={str(it["atom"].get("expect") or "")[:320]}'
            for it in sub
        )
        return (
            f"Task: {tid} ({todo[0].get('title', '')}) | Model: {model_name}\n\n"
            f"=== GAME SOURCE ({entry_path.name}) ===\n{src_txt}\n\n"
            + (f"=== CAPTURED RUNTIME EVIDENCE EXCERPTS ===\n{rt_txt}\n\n" if rt_txt else "")
            + f"=== ATOMS TO VERIFY ===\n{ablock}"
        )

    async def _slot(slot_idx: int, sub: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        try:
            parsed, _ = await call_llm(
                HYBRID_CODE_SYSTEM,
                _build_prompt(sub),
                None,
                judge_effort,
                240,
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
                ev = str(row.get("evidence") or "")[:360]
                miss = str(row.get("missing") or "")[:300]
                if ans == "yes":
                    st, ur, rsn = "PASS", None, ev
                elif ans == "no":
                    st, ur, rsn = "FAIL", None, ev
                else:
                    st, ur, rsn = "UNKNOWN", "insufficient_evidence", miss or ev
                out[aid] = {"slot": slot_idx, "status": st, "unknown_reason": ur, "reasoning": rsn, "confidence": conf, "precondition_verified": pv}
            return out
        except Exception as exc:
            return {
                it["atom_id"]: {"slot": slot_idx, "status": "UNKNOWN", "unknown_reason": "judge_error", "reasoning": f"{type(exc).__name__}: {exc}"[:240], "confidence": None, "precondition_verified": None}
                for it in sub
            }

    s1_map, s2_map = await asyncio.gather(_slot(1, todo), _slot(2, todo))
    need_tie = []
    for it in todo:
        aid = it["atom_id"]
        s1, s2 = s1_map[aid], s2_map[aid]
        if any(s.get("unknown_reason") in {"judge_error", "invalid_judge_answer"} for s in (s1, s2)):
            continue
        sts = [s1["status"], s2["status"]]
        if set(sts) == {"PASS", "UNKNOWN"} and not any(s.get("precondition_verified") is False for s in (s1, s2)):
            need_tie.append(it)

    tie_map = await _slot(3, need_tie) if need_tie else {}
    for it in todo:
        aid = it["atom_id"]
        slots = [s1_map[aid], s2_map[aid]]
        psts = [s["status"] for s in slots]
        if psts[0] == psts[1] and psts[0] in {"PASS", "FAIL"}:
            confs = [_norm_conf(s.get("confidence")) for s in slots]
            all_pv = all(s.get("precondition_verified") is True for s in slots)
            if all(c == "low" for c in confs):
                res = {"status": "UNKNOWN", "reason": "low_confidence", "reasoning": "low confidence", "slots": slots, "agreed": False}
            elif psts[0] == "FAIL" and not (all_pv and all(c == "high" for c in confs)):
                res = {"status": "UNKNOWN", "reason": "fail_requires_verified_high", "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": False}
            elif psts[0] == "PASS" and not all_pv:
                res = {"status": "UNKNOWN", "reason": "pass_requires_verified_precondition", "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": False}
            else:
                res = {"status": psts[0], "reason": None, "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": True}
        elif aid in tie_map:
            t = tie_map[aid]
            slots = slots + [t]
            has_blocker = any(s.get("status") == "FAIL" or s.get("precondition_verified") is False for s in slots)
            if t["status"] == "PASS" and not has_blocker:
                ws = [s for s in slots if s["status"] == "PASS"]
                confs = [_norm_conf(s.get("confidence")) for s in ws]
                if len(ws) >= 2 and all(s.get("precondition_verified") is True for s in ws) and all(c in {"high", "medium"} for c in confs) and any(c == "high" for c in confs):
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
    by_aid = {it["atom_id"]: it for it in all_items}
    matrix = json.loads(Path(args.matrix_file).read_text(encoding="utf-8"))
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    tasks_filter = {t.strip() for t in args.tasks.split(",") if t.strip()}
    out_root = Path(args.out_dir)
    route_a_root = Path(args.route_a_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    # Select target atoms: by default, UNKNOWN for this model AND has `code` in evidence_kinds (or audio/export contract)
    jobs: list[tuple[str, str, list[dict[str, Any]], Path]] = []
    for m in models:
        by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in matrix:
            tid = row["task_id"]
            if tasks_filter and tid not in tasks_filter:
                continue
            if args.only_all5_unknown and row.get("subtier") != "all_5_unknown":
                continue
            if row["verdicts"].get(m) != "UNKNOWN":
                continue
            it = by_aid.get(row["atom_id"])
            if not it:
                continue
            evk = set(it.get("evidence_kinds") or [])
            if args.code_only and "code" not in evk:
                continue
            by_task[tid].append(it)

        for tid in sorted(by_task):
            t_atoms = by_task[tid]
            entry_str = (t_atoms[0].get("models") or {}).get(m)
            if not entry_str or not Path(entry_str).is_file():
                continue
            entry_path = Path(entry_str)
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
            m, tid, b_atoms, ep, route_a_root, out_root, call_llm, judge_effort=judge_effort, force=args.force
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
    ap.add_argument("--matrix-file", required=True)
    ap.add_argument("--route-a-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--models", required=True)
    ap.add_argument("--tasks", default="")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--api-concurrency", type=int, default=12)
    ap.add_argument("--max-rpm", type=float, default=0.0)
    ap.add_argument("--only-all5-unknown", action="store_true")
    ap.add_argument("--code-only", action="store_true", default=True)
    ap.add_argument("--force", action="store_true")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
