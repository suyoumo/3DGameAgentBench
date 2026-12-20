#!/usr/bin/env python3
"""High-utilization (40-45 / 45 API concurrency) HardBench-Core v3.1 evaluator
for the 3 target models:
  1. deepseekv4flashvision  (65/65 official tasks)
  2. MiniMax-M4             (delta 20 new tasks from 60-task package; skips existing 40)
  3. qwen3.8-max            (58/65 official tasks)

Architecture designed to sustain 40+ live API concurrency across CH1-CH3 (15x3=45):
  - Global browser semaphore (`--max-browser`, default 8) wraps `cartographer.execute_scenario`
    at runtime (without modifying cartographer.py / evaluator_sha256) so WebGL never starves.
  - High Stage 1 task fan-out (`--s1-tasks-per-ch`, default 10 -> 30 in-flight tasks across 3 CH)
    so while <=8 tasks capture in Chromium, 22+ tasks drive Cartographer planning & Route-A judging.
  - Streaming / Pipelined Stage 2: the instant ANY Stage 1 task finishes, its Stage 1 UNKNOWN
    atoms are pushed into a shared Stage 2 queue sharing the same 3x15=45 channel LLM callers,
    backfilling any momentary browser-bound dip to keep API concurrency pinned at 40-45.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import csv
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
RUNS_17M = Path(os.environ.get("HARDBENCH_RUNS_17M", "./runs_17models"))
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(OUT_12M))

import run_multi_models_4ch_v31 as R  # noqa: E402
import run_smart_source_unlock_v31 as s2v31  # noqa: E402
from app.services.lean_assertion import cartographer as CART  # noqa: E402
from app.services.lean_assertion.run_discovery import game_html_files, html_entry_rank  # noqa: E402

PKG_DEEPSEEK = RUNS_17M / "deepseekv4flashvision_准出67题"
PKG_MINIMAX = RUNS_17M / "MiniMax-M4_准出65题_已跑齐60题_末轮_20261211"
PKG_QWEN = RUNS_17M / "qwen3.8-max_准出60题"


def _task_id_from_slug(slug: str, official_set: set[str]) -> str | None:
    m_t = re.match(r"^8\d\d_(\d+)_", slug)
    if m_t:
        return f"T{int(m_t.group(1)):03d}"
    m_tu = re.match(r"^([TU])_?0*(\d+)[_-]?", slug, re.I)
    if m_tu:
        return f"{m_tu.group(1).upper()}{int(m_tu.group(2)):03d}"
    m_u = re.match(r"^(\d+)_", slug)
    if m_u:
        cand_u = f"U{int(m_u.group(1)):03d}"
        if cand_u in official_set:
            return cand_u
        return f"T{int(m_u.group(1)):03d}"
    return None


def discover_deepseek_entries(root: Path, official_set: set[str]) -> dict[str, str]:
    entries: dict[str, str] = {}
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        tid = _task_id_from_slug(d.name, official_set)
        if not tid:
            continue
        cands = game_html_files(d)
        if cands:
            entries[tid] = str(max(cands, key=lambda p: html_entry_rank(p.relative_to(d))))
    return entries


def discover_minimax_entries(root: Path, official_set: set[str]) -> dict[str, str]:
    entries: dict[str, str] = {}
    m_csv = root / "manifest.csv"
    if m_csv.is_file():
        with m_csv.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.reader(fh):
                if not row:
                    continue
                slug = row[0].strip()
                tid = _task_id_from_slug(slug, official_set)
                hp = root / slug / "index.html"
                if tid and hp.is_file():
                    entries[tid] = str(hp)
    return entries


def discover_qwen_entries(root: Path, official_set: set[str]) -> dict[str, str]:
    entries: dict[str, str] = {}
    csv_p = root / "任务清单.csv"
    if csv_p.is_file():
        with csv_p.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                tname = (row.get("task") or row["task_id"]).strip()
                rel_entry = (row.get("final_entry") or row["entry"]).strip()
                hp = root / rel_entry
                if not hp.resolve().is_relative_to(root.resolve()):
                    raise ValueError(f"Entry outside package: {rel_entry}")
                # The 20261211 CSV points at artifact/rounds/cp1 even inside round-10.
                if row.get("rounds") and re.fullmatch(r"cp[0-9]+", hp.parent.name, re.I):
                    target = int(row["rounds"])
                    choices = [p for p in hp.parent.parent.glob("cp*/index.html")
                               if re.fullmatch(r"cp0*" + str(target), p.parent.name, re.I)
                               and p.is_file() and p.resolve().is_relative_to(root.resolve())]
                    if len(choices) != 1:
                        raise ValueError(f"Expected one cp{target} for {tname}, got {choices}")
                    hp = choices[0]
                tail = tname.split("__", 1)[1] if "__" in tname else tname
                tid = _task_id_from_slug(tail, official_set)
                if tid and hp.is_file():
                    entries[tid] = str(hp)
    return entries


def _is_s1_done(model: str, tid: str) -> bool:
    tdir = OUT_12M / model / "stage1_route_a_v5" / model / tid
    if not (tdir / "summary.json").is_file():
        return False
    rfs = list((tdir / "atoms").glob("*/result.json")) if (tdir / "atoms").is_dir() else []
    if not rfs:
        return True
    err_cnt = 0
    for rf in rfs:
        try:
            d = json.loads(rf.read_text(encoding="utf-8"))
            if d.get("status") not in {"PASS", "FAIL"}:
                rsn = str(d.get("reason") or d.get("unknown_reason") or "")
                if "judge_error" in rsn or "scenario_execution_error" in rsn:
                    err_cnt += 1
        except Exception:
            err_cnt += 1
    return (err_cnt / len(rfs)) < 0.5


def _pending_s2_batches_for_task(
    model: str,
    tid: str,
    atoms: list[dict[str, Any]],
    batch_size: int = 4,
) -> list[list[dict[str, Any]]]:
    s1_dir = OUT_12M / model / "stage1_route_a_v5" / model / tid
    s2_dir = OUT_12M / model / "stage2_hybrid_v2" / model / tid
    s1_decided: set[str] = set()
    if (s1_dir / "atoms").is_dir():
        for rf in (s1_dir / "atoms").glob("*/result.json"):
            try:
                d = json.loads(rf.read_text(encoding="utf-8"))
                if R.is_valid_route_a_verdict(d) in {"PASS", "FAIL"}:
                    aid = d.get("atom_id")
                    if aid:
                        s1_decided.add(str(aid))
            except Exception:
                pass
    pending: list[dict[str, Any]] = []
    for it in atoms:
        aid = it["atom_id"]
        if aid in s1_decided:
            continue
        rf = s2_dir / R._safe(aid) / "result.json"
        if rf.is_file():
            try:
                d = json.loads(rf.read_text(encoding="utf-8"))
                if d.get("status") in {"PASS", "FAIL", "UNKNOWN"} and not all(
                    s.get("unknown_reason") == "judge_error" for s in (d.get("slots") or [])
                ):
                    continue
            except Exception:
                pass
        pending.append(it)
    return [pending[i : i + batch_size] for i in range(0, len(pending), batch_size)]


async def run_pipelined(
    models: list[str],
    by_mt: dict[tuple[str, str], list[dict[str, Any]]],
    entries_by_model: dict[str, dict[str, str]],
    env: dict[str, str],
    *,
    s1_tasks_per_ch: int = 10,
    s2_slots_per_ch: int = 8,
    max_browser: int = 8,
    batch_size: int = 4,
    max_source_chars: int = 520000,
) -> None:
    t0 = time.monotonic()
    raw_ch_cfgs = [
        ("CH1", 15, 0.0),
        ("CH2", 15, 0.0),
        ("CH3", 15, 0.0),
    ]
    ch_cfgs = R.preflight_filter_channels(env, raw_ch_cfgs)
    total_api_conc = sum(int(c[1]) for c in ch_cfgs)

    # Runtime global browser semaphore wrapping cartographer.execute_scenario
    # Keeps <= max_browser Chromium contexts active simultaneously without touching cartographer.py
    browser_sem = asyncio.Semaphore(max(1, int(max_browser)))
    orig_exec_sc = CART.execute_scenario

    async def _throttled_exec_sc(*args: Any, **kwargs: Any) -> Any:
        async with browser_sem:
            return await orig_exec_sc(*args, **kwargs)

    CART.execute_scenario = _throttled_exec_sc

    # Partition tasks into pending Stage 1 vs already-done Stage 1 (feed directly to Stage 2)
    s1_pending: list[tuple[str, str]] = []
    s2_initial: list[tuple[str, str, list[dict[str, Any]]]] = []
    for (m, tid) in sorted(by_mt):
        R.verify_reused_source(OUT_12M, m, tid, Path(entries_by_model[m][tid]),
                               judge_models={env[f"{c[0]}_MODEL"].strip() for c in ch_cfgs}, judge_effort="xhigh")
        if _is_s1_done(m, tid):
            for b in _pending_s2_batches_for_task(m, tid, by_mt[(m, tid)], batch_size=batch_size):
                s2_initial.append((m, tid, b))
        else:
            s1_pending.append((m, tid))

    # Interleave heavy & light tasks so fast tasks finish early and start feeding Stage 2!
    s1_pending.sort(key=lambda mt: (len(by_mt[mt]), mt[0], mt[1]))
    interleaved: list[tuple[str, str]] = []
    lo, hi = 0, len(s1_pending) - 1
    take_hi = False
    while lo <= hi:
        if take_hi:
            interleaved.append(s1_pending[hi])
            hi -= 1
        else:
            interleaved.append(s1_pending[lo])
            lo += 1
        take_hi = not take_hi
    s1_pending = interleaved

    s1_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    for item in s1_pending:
        s1_queue.put_nowait(item)

    s2_queue: asyncio.Queue[tuple[str, str, list[dict[str, Any]]] | None] = asyncio.Queue()
    for item in s2_initial:
        s2_queue.put_nowait(item)

    total_s1 = len(s1_pending)
    done_s1 = 0
    s1_totals: Counter[str] = Counter()
    s1_errs: list[tuple[str, str, str]] = []

    enqueued_s2_batches = len(s2_initial)
    done_s2_batches = 0
    s2_totals: Counter[str] = Counter()

    # Active in-flight API call counter across all channels
    inflight_api = 0
    peak_api = 0

    print(
        f"[STAGE1] models={models} pending_units={total_s1} skipped_done={len(by_mt)-total_s1} "
        f"total_api_conc={total_api_conc} total_task_conc={s1_tasks_per_ch * len(ch_cfgs)} "
        f"max_browser={max_browser} initial_s2_batches={len(s2_initial)}",
        flush=True,
    )

    # Build one shared 15-conc LLM caller per channel (shared by S1 + S2 on that channel)
    callers: dict[str, Any] = {}
    for ch, api_conc, rpm in ch_cfgs:
        base_caller = R.make_openai_llm_caller(
            base_url=env[f"{ch}_BASE_URL"],
            api_key=env[f"{ch}_API_KEY"],
            model=env[f"{ch}_MODEL"],
            api_concurrency=int(api_conc),
            max_rpm=float(rpm),
        )

        def _wrap_caller(fn: Any) -> Any:
            async def _tracked(*args: Any, **kwargs: Any) -> Any:
                nonlocal inflight_api, peak_api
                inflight_api += 1
                if inflight_api > peak_api:
                    peak_api = inflight_api
                try:
                    return await fn(*args, **kwargs)
                finally:
                    inflight_api -= 1
            _tracked._judge_model = fn._judge_model
            return _tracked

        callers[ch] = _wrap_caller(base_caller)

    s1_done_event = asyncio.Event()

    async def _s1_worker(ch: str, slot_id: int) -> None:
        nonlocal done_s1, enqueued_s2_batches
        call_llm = callers[ch]
        while True:
            try:
                m, tid = s1_queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            atoms = by_mt[(m, tid)]
            s1_dir = OUT_12M / m / "stage1_route_a_v5"
            s1_dir.mkdir(parents=True, exist_ok=True)
            ts = time.monotonic()
            try:
                summary = await CART.run_task_cartographer(
                    m,
                    tid,
                    atoms,
                    s1_dir,
                    call_llm,
                    step1_effort="max",
                    cartographer_effort="xhigh",
                    repair_effort="max",
                    judge_effort="xhigh",
                    scenario_concurrency=1,
                    force=False,
                    original_total_atoms=len(atoms),
                )
                done_s1 += 1
                cnts = summary.get("counts") or {}
                for k, v in cnts.items():
                    s1_totals[k] += int(v)
                # Immediately pipeline Stage 1 UNKNOWNs into Stage 2!
                new_batches = _pending_s2_batches_for_task(m, tid, atoms, batch_size=batch_size)
                for b in new_batches:
                    s2_queue.put_nowait((m, tid, b))
                    enqueued_s2_batches += 1
                print(
                    f"[STAGE1 {ch}#{slot_id}] DONE {m}/{tid} ({len(atoms)}a) in {time.monotonic()-ts:.1f}s "
                    f"-> {cnts} | +s2={len(new_batches)}b | progress={done_s1}/{total_s1} "
                    f"elapsed={time.monotonic()-t0:.0f}s | inflight_api={inflight_api}/{total_api_conc} (peak={peak_api})",
                    flush=True,
                )
            except Exception as exc:
                done_s1 += 1
                msg = f"{type(exc).__name__}: {exc}"[:200]
                s1_errs.append((m, tid, msg))
                print(
                    f"[STAGE1 {ch}#{slot_id}] ERR {m}/{tid}: {msg} | progress={done_s1}/{total_s1} "
                    f"elapsed={time.monotonic()-t0:.0f}s",
                    flush=True,
                )
            finally:
                s1_queue.task_done()

    async def _s2_worker(ch: str, slot_id: int) -> None:
        nonlocal done_s2_batches
        call_llm = callers[ch]
        while True:
            item = await s2_queue.get()
            if item is None:
                s2_queue.task_done()
                return
            m, tid, batch = item
            hp = Path(entries_by_model[m][tid])
            ra_roots = [OUT_12M / m / "stage1_route_a_v5"]
            s2_dir = OUT_12M / m / "stage2_hybrid_v2"
            s2_dir.mkdir(parents=True, exist_ok=True)
            try:
                res = await s2v31.judge_smart_batch(
                    m,
                    tid,
                    batch,
                    hp,
                    ra_roots,
                    s2_dir,
                    call_llm,
                    judge_effort="xhigh",
                    max_source_chars=max_source_chars,
                )
                for st in res.values():
                    s2_totals[st] += 1
                done_s2_batches += 1
                if done_s2_batches % 10 == 0 or (s1_done_event.is_set() and s2_queue.empty()):
                    print(
                        f"[STAGE2 {ch}#{slot_id}] batch {done_s2_batches}/{enqueued_s2_batches} ({m}/{tid}, {len(batch)}a) "
                        f"| totals={dict(s2_totals)} | elapsed={time.monotonic()-t0:.0f}s "
                        f"| inflight_api={inflight_api}/{total_api_conc} (peak={peak_api})",
                        flush=True,
                    )
            except Exception as exc:
                done_s2_batches += 1
                s2_totals["EXC"] += len(batch)
                print(f"[STAGE2 {ch}#{slot_id}] ERR {m}/{tid}: {type(exc).__name__}: {exc}", flush=True)
            finally:
                s2_queue.task_done()

    async def _heartbeat() -> None:
        while not s1_done_event.is_set() or not s2_queue.empty():
            await asyncio.sleep(60)
            print(
                f"[HEARTBEAT] elapsed={time.monotonic()-t0:.0f}s | S1={done_s1}/{total_s1} "
                f"| S2={done_s2_batches}/{enqueued_s2_batches} "
                f"| inflight_api={inflight_api}/{total_api_conc} (peak={peak_api})",
                flush=True,
            )

    s2_workers = [
        asyncio.create_task(_s2_worker(ch, i + 1))
        for ch, _, _ in ch_cfgs
        for i in range(s2_slots_per_ch)
    ]
    hb_task = asyncio.create_task(_heartbeat())

    # Run all Stage 1 workers concurrently
    await asyncio.gather(*(
        _s1_worker(ch, i + 1)
        for ch, _, _ in ch_cfgs
        for i in range(s1_tasks_per_ch)
    ))
    s1_done_event.set()
    print(
        f"[STAGE1 COMPLETE] wall={time.monotonic()-t0:.1f}s ok={total_s1 - len(s1_errs)}/{total_s1} "
        f"totals={dict(s1_totals)} | enqueued_s2={enqueued_s2_batches}b",
        flush=True,
    )
    if s1_errs:
        print(f"[STAGE1 ERRS] {s1_errs}", flush=True)

    # Signal Stage 2 workers to drain and exit
    for _ in s2_workers:
        s2_queue.put_nowait(None)
    await asyncio.gather(*s2_workers)
    hb_task.cancel()
    CART.execute_scenario = orig_exec_sc

    print(
        f"[STAGE2 COMPLETE] wall={time.monotonic()-t0:.1f}s batches={done_s2_batches}/{enqueued_s2_batches} "
        f"totals={dict(s2_totals)} | peak_api={peak_api}/{total_api_conc}",
        flush=True,
    )


async def main_async(args: argparse.Namespace) -> int:
    t_all = time.monotonic()
    env = R.load_env(R.ENV_FILE)
    manifest = json.loads(R.V31_MANIFEST.read_text(encoding="utf-8"))
    official_set = {r["task_id"] for r in manifest}

    ds_entries = discover_deepseek_entries(PKG_DEEPSEEK, official_set)
    mm_all = discover_minimax_entries(PKG_MINIMAX, official_set)
    qw_entries = discover_qwen_entries(PKG_QWEN, official_set)

    # MiniMax-M4: skip already-evaluated 40 tasks, ONLY evaluate the genuinely new 20 tasks
    mm_s1_dir = OUT_12M / "MiniMax-M4" / "stage1_route_a_v5" / "MiniMax-M4"
    mm_existing = {d.name for d in mm_s1_dir.iterdir() if d.is_dir()} if mm_s1_dir.is_dir() else set()
    mm_delta = {tid: hp for tid, hp in mm_all.items() if tid in official_set and tid not in mm_existing}

    entries_by_model = {
        "deepseekv4flashvision": {tid: hp for tid, hp in ds_entries.items() if tid in official_set},
        "MiniMax-M4": mm_delta,
        "qwen3.8-max": {tid: hp for tid, hp in qw_entries.items() if tid in official_set},
    }
    models = ["deepseekv4flashvision", "MiniMax-M4", "qwen3.8-max"]

    by_mt: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for m in models:
        ent = entries_by_model[m]
        R.inject_model_entries(manifest, m, ent)
        for r in manifest:
            if r["task_id"] in ent:
                by_mt[(m, r["task_id"])].append(r)
        atoms_cnt = sum(len(by_mt[(m, t)]) for t in ent)
        print(f"=== TARGET {m:24s}: {len(ent):2d} tasks ({atoms_cnt:3d} atoms) ===", flush=True)

    print(f"=== TOTAL TARGETS: {len(by_mt)} tasks across 3 models ===", flush=True)
    if args.dry_run:
        print("MiniMax-M4 delta tasks:", sorted(mm_delta.keys()))
        return 0

    await run_pipelined(
        models,
        by_mt,
        entries_by_model,
        env,
        s1_tasks_per_ch=args.s1_tasks_per_ch,
        s2_slots_per_ch=args.s2_slots_per_ch,
        max_browser=args.max_browser,
        batch_size=4,
        max_source_chars=520000,
    )

    print("\n=== FINAL 3-MODEL SUMMARY ===", flush=True)
    for m in models:
        import run_pair_20261210_opt_v31 as OPT
        sc = OPT.score_model(m, manifest)
        print(
            f"[FINAL {m:24s}] tasks={sc['tasks']:2d}/65 counts={sc['counts']} "
            f"Dec={sc['decided_pct']:5.1f}% IRT-DW2={sc['irt_dw2_pct']:5.1f}% "
            f"Raw-DW2={sc['raw_dw2_pct']:5.1f}% theta={sc['theta']:+.3f}",
            flush=True,
        )
    print(f"=== ALL DONE for {models} in {time.monotonic()-t_all:.1f}s ===", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--s1-tasks-per-ch", type=int, default=10, help="Stage 1 concurrent tasks per channel (default 10 -> 30 total)")
    ap.add_argument("--s2-slots-per-ch", type=int, default=8, help="Pipelined Stage 2 workers per channel (default 8 -> 24 total)")
    ap.add_argument("--max-browser", type=int, default=8, help="Global max concurrent Playwright Chromium scenarios (default 8)")
    ap.add_argument("--dry-run", action="store_true")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
