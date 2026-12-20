#!/usr/bin/env python3
"""Multi-model 4-channel 50+ API concurrency HardBench-Core v3.1 evaluator.

Runs the official v3.1 2-stage pipeline across one or more new models using a
shared dynamic queue over all 4 API keys (52 total API concurrency):
  Stage 1: Route A v5 (fixed Cartographer + Playwright Chromium + dual-xhigh judge)
  Stage 2: Smart Zero-Truncation Multi-File Source + Runtime Context Hybrid v2 v3.1

All outputs and logs are persisted permanently under:
  <HARDBENCH_OUT_12M>/<model>/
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
import urllib.error
import urllib.request

REPO_ROOT = Path(os.environ.get("HARDBENCH_REPO_ROOT", str(Path(__file__).resolve().parents[2])))
SCRIPT_DIR = Path(__file__).resolve().parent
OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
BASE_5M = Path(os.environ.get("HARDBENCH_BASE_5M", "./eval_results_5models"))
RUNS_17M = Path(os.environ.get("HARDBENCH_RUNS_17M", "./runs_17models"))
V31_MANIFEST = Path(os.environ.get("HARDBENCH_V31_MANIFEST", str(OUT_12M / "hardbench_frozen_AG_V3_H4_IRT_DW2.json")))
ENV_FILE = Path(os.environ.get("HARDBENCH_ENV_FILE", str(BASE_5M / ".channels_local.env")))

sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "runtime_module"))
sys.path.insert(0, str(REPO_ROOT / "authoring_module"))
sys.path.insert(0, str(SCRIPT_DIR))

from app.services.lean_assertion.cartographer import (  # noqa: E402
    _safe,
    make_openai_llm_caller,
    run_task_cartographer,
)
from app.services.lean_assertion.run_discovery import (  # noqa: E402
    discover_model_entries,
    game_html_files,
    html_entry_rank,
    verify_reused_source,
    inject_model_entries,
    is_valid_route_a_verdict,
)
from codex_llm_caller import (  # noqa: E402
    TRANSPORT as CODEX_TRANSPORT,
    bind_output_root,
    channel_transport,
    codex_login_problem,
    judge_identity,
    make_channel_llm_caller,
)
import run_smart_source_unlock_v31 as s2v31  # noqa: E402


MAX_GLOBAL_CHROMIUM = 6


def preflight_filter_channels(
    env: dict[str, str],
    ch_cfgs: list[tuple[Any, ...]],
    *, timeout_s: float = 12.0,
) -> list[tuple[Any, ...]]:
    """Probe configured channels before launching workers; drop 402/404/broken channels."""
    healthy: list[tuple[Any, ...]] = []
    for cfg in ch_cfgs:
        ch = str(cfg[0])
        if channel_transport(env, ch) == CODEX_TRANSPORT:
            # A subscription channel: check the login only (a probe request would spend quota).
            binary = env.get(f"{ch}_CODEX_BIN", "").strip() or "codex"
            problem = codex_login_problem(binary)
            if problem:
                print(f"[PREFLIGHT] DROP {ch} (codex-cli): {problem}", flush=True)
            else:
                print(f"[PREFLIGHT] OK   {ch} (codex-cli, {env.get(f'{ch}_MODEL', '')}, logged in)", flush=True)
                healthy.append(cfg)
            continue
        base_url = env.get(f"{ch}_BASE_URL", "").rstrip("/")
        api_key = env.get(f"{ch}_API_KEY", "")
        model = env.get(f"{ch}_MODEL", "step-5")
        if not base_url or not api_key:
            print(f"[PREFLIGHT] DROP {ch}: missing BASE_URL or API_KEY", flush=True)
            continue
        is_kimi = "kimi" in model.lower() or "k3" in model.lower()
        req_payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": "ok"}],
            "max_tokens": 4,
        }
        if is_kimi:
            req_payload["temperature"] = 1.0
        req = urllib.request.Request(
            base_url + "/chat/completions",
            data=json.dumps(req_payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "claude-code/1.0",
            },
        )
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                dt_ms = round((time.monotonic() - t0) * 1000)
                print(f"[PREFLIGHT] OK   {ch} ({model}, HTTP {resp.status}, {dt_ms}ms)", flush=True)
                healthy.append(cfg)
        except urllib.error.HTTPError as exc:
            err_txt = exc.read().decode("utf-8", errors="replace")[:120]
            low_err = err_txt.lower()
            is_quota = any(p in low_err for p in ("usage limit", "5-hour", "insufficient_quota", "exceeded_current_quota"))
            if exc.code in (400, 401, 402, 403, 404) or is_quota:
                print(f"[PREFLIGHT] DROP {ch} (HTTP {exc.code}): {err_txt}", flush=True)
            else:
                print(f"[PREFLIGHT] WARN {ch} (HTTP {exc.code}, keeping): {err_txt}", flush=True)
                healthy.append(cfg)
        except Exception as exc:
            print(f"[PREFLIGHT] DROP {ch} ({type(exc).__name__}): {exc}", flush=True)
    if not healthy:
        raise RuntimeError("[PREFLIGHT] All configured API channels failed health probe; aborting.")
    return healthy


def cap_stage1_chromium_concurrency(
    ch_cfgs: list[tuple[str, int, float, int, int]],
    max_chromium: int = MAX_GLOBAL_CHROMIUM,
) -> list[tuple[str, int, float, int, int]]:
    """Cap total Stage 1 Chromium contexts (sum(task_conc * scen_conc)) to prevent WebGL starvation."""
    total_ctx = sum(max(1, int(c[3])) * max(1, int(c[4])) for c in ch_cfgs)
    if total_ctx <= max_chromium:
        return ch_cfgs
    capped: list[tuple[str, int, float, int, int]] = []
    per_ch = max(1, max_chromium // max(1, len(ch_cfgs)))
    rem = max(0, max_chromium - per_ch * len(ch_cfgs))
    for idx, (ch, api_conc, rpm, _tc, _sc) in enumerate(ch_cfgs):
        tc = per_ch + (1 if idx < rem else 0)
        capped.append((ch, api_conc, rpm, tc, 1))
    print(
        f"[STAGE1-GUARD] Capped total Chromium contexts from {total_ctx} -> "
        f"{sum(c[3] * c[4] for c in capped)} (max={max_chromium})",
        flush=True,
    )
    return capped


# Cartographer steps that take screenshots (plus `step_until` with `burst_on_hit`). A planned scenario
# with none of them (telemetry only: inspect / sample_60hz / step ...) always ends with 0 shots;
# re-running it repeats the same result.
SHOT_OPS = frozenset({"screenshot", "look", "burst"})


def _takes_shots(step: Any) -> bool:
    if not isinstance(step, dict):
        return False
    op = str(step.get("op") or step.get("tool") or "").strip().lower()
    return op in SHOT_OPS or (op == "step_until" and bool(step.get("burst_on_hit")))


def shotless_by_design(task_dir: Path) -> set[str]:
    """Ids of scenarios that contain no screenshot step.

    Planned scenarios are read from cartographer_plan.json. Scenarios added after planning
    (TRAJ-REPAIR `_r2`, EV-REPAIR `_evrep`) are never written back to the plan, so they are judged by
    the steps their evidence pack recorded: a run that never attempted a screenshot ends with 0 shots
    every time.
    """
    try:
        plan = json.loads((task_dir / "cartographer_plan.json").read_text(encoding="utf-8"))
    except Exception:
        return set()
    ids: set[str] = set()
    planned: set[str] = set()
    for sc in (plan.get("scenarios") if isinstance(plan, dict) else None) or []:
        if isinstance(sc, dict) and sc.get("id"):
            planned.add(str(sc["id"]))
        steps = sc.get("steps") if isinstance(sc, dict) else None
        if not isinstance(steps, list) or not steps:
            continue
        if not any(_takes_shots(st) for st in steps) and sc.get("id"):
            ids.add(str(sc["id"]))
    for ep in sorted((task_dir / "scenarios").glob("*/evidence_pack.json")):
        try:
            pack = json.loads(ep.read_text(encoding="utf-8"))
        except Exception:
            continue
        sid = str(pack.get("scenario_id") or ep.parent.name)
        events = pack.get("events") if isinstance(pack, dict) else None
        if sid in planned or not isinstance(events, list) or not events:
            continue
        if not any(_takes_shots(ev) or str(ev.get("op") or "") == "screenshot_skipped"
                   for ev in events if isinstance(ev, dict)):
            ids.add(sid)
    return ids


# Errors raised by the planner's own step scripts (`steer`/`step_until`/`inspect` JS, rejected
# expressions, empty replays). The plan, the game and the stepped clock are fixed, so a re-run
# reproduces them exactly; only infrastructure errors (wall cap, scenario_exception, failed click
# ...) can be transient.
_SCRIPT_ERROR_RE = re.compile(r"^(?:(?:steer|step_until|inspect)\([^)]*\)(?: rejected)?: |inspect_rejected: |replay_compare\([^)]*\): empty steps)")


def transient_errors(pack: dict[str, Any]) -> list[str]:
    """Scenario errors that a re-run might not repeat (everything except planner script errors)."""
    return [str(e) for e in pack.get("errors") or [] if not _SCRIPT_ERROR_RE.match(str(e))]


def unexpected_zero_shots(pack: dict[str, Any], shotless: set[str]) -> bool:
    """0 shots counts as a failure unless the scenario was planned without screenshots and hit no
    transient (infrastructure) error."""
    if pack.get("shots"):
        return False
    return str(pack.get("scenario_id") or "") not in shotless or bool(transient_errors(pack))


def _find_poisoned_scenarios(task_dir: Path) -> list[Path]:
    bad: list[Path] = []
    sc_root = task_dir / "scenarios"
    if not sc_root.is_dir():
        return bad
    shotless = shotless_by_design(task_dir)
    for ep in sorted(sc_root.glob("*/evidence_pack.json")):
        try:
            pk = json.loads(ep.read_text(encoding="utf-8"))
            errs = pk.get("errors") or []
            if unexpected_zero_shots(pk, shotless) or any("wall cap" in str(e) or "hard timeout" in str(e) for e in errs):
                bad.append(ep.parent)
        except Exception:
            bad.append(ep.parent)
    return bad


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def load_decided_stage1(stage1_root: Path, model: str) -> set[tuple[str, str]]:
    decided: set[tuple[str, str]] = set()
    mdir = stage1_root / model
    if not mdir.is_dir():
        return decided
    for rf in mdir.rglob("result.json"):
        try:
            d = json.loads(rf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if is_valid_route_a_verdict(d) in {"PASS", "FAIL"}:
            tid, aid = d.get("task_id"), d.get("atom_id")
            if tid and aid:
                decided.add((str(tid), str(aid)))
    return decided


async def run_stage1_multi(
    by_mt: dict[tuple[str, str], list[dict[str, Any]]],
    env: dict[str, str],
    ch_cfgs: list[tuple[str, int, float, int, int]],
    *,
    max_chromium: int = MAX_GLOBAL_CHROMIUM,
) -> None:
    # One judge per output root: Codex and API (step-5) judgements never share a directory.
    bind_output_root(OUT_12M, judge_identity(env, [str(c[0]) for c in ch_cfgs]))

    def _is_healthy_s1_task(task_dir: Path) -> bool:
        if not (task_dir / "summary.json").is_file():
            return False
        sc_packs = list((task_dir / "scenarios").glob("*/evidence_pack.json")) if (task_dir / "scenarios").is_dir() else []
        if sc_packs:
            bad_sc = len(_find_poisoned_scenarios(task_dir))
            if (bad_sc / len(sc_packs)) >= 0.5:
                return False
        atoms_dir = task_dir / "atoms"
        rfs = list(atoms_dir.rglob("result.json")) if atoms_dir.is_dir() else list(task_dir.rglob("result.json"))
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

    ch_cfgs = preflight_filter_channels(env, ch_cfgs)
    ch_cfgs = cap_stage1_chromium_concurrency(ch_cfgs, max_chromium=max_chromium)

    t0 = time.monotonic()
    pending: list[tuple[str, str]] = []
    skipped = 0
    unhealthy_requeued = 0
    for (m, tid) in sorted(by_mt):
        verify_reused_source(OUT_12M, m, tid, Path(by_mt[m, tid][0]["models"][m]),
                             judge_models={env[f"{c[0]}_MODEL"].strip() for c in ch_cfgs}, judge_effort="xhigh")
        s1_dir = OUT_12M / m / "stage1_route_a_v5"
        tdir = s1_dir / m / tid
        if _is_healthy_s1_task(tdir):
            skipped += 1
        else:
            if (tdir / "summary.json").is_file():
                unhealthy_requeued += 1
                (tdir / "summary.json").unlink(missing_ok=True)
            pending.append((m, tid))
    if unhealthy_requeued:
        print(f"[STAGE1] Re-queued {unhealthy_requeued} unhealthy tasks (>=50% judge/execution errors)", flush=True)

    pending.sort(key=lambda mt: (-len(by_mt[mt]), mt[0], mt[1]))
    print(
        f"[STAGE1] pending_units={len(pending)} skipped_done={skipped} "
        f"total_api_conc={sum(c[1] for c in ch_cfgs)} total_task_conc={sum(c[3] for c in ch_cfgs)}",
        flush=True,
    )
    if not pending:
        return

    queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    for mt in pending:
        queue.put_nowait(mt)

    done_units = 0
    err_units: list[tuple[str, str, str]] = []
    tot_counts: Counter[str] = Counter()
    heal_sem = asyncio.Semaphore(2)

    async def _channel_worker(ch: str, api_conc: int, rpm: float, task_conc: int, scen_conc: int) -> None:
        nonlocal done_units
        call_llm = make_channel_llm_caller(env, ch, api_concurrency=api_conc, max_rpm=rpm,
                                           record_root=OUT_12M / "_codex_calls")

        async def _slot(slot_id: int) -> None:
            nonlocal done_units
            while True:
                try:
                    m, tid = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                atoms = by_mt[(m, tid)]
                s1_dir = OUT_12M / m / "stage1_route_a_v5"
                s1_dir.mkdir(parents=True, exist_ok=True)
                t_start = time.monotonic()
                try:
                    summary = await run_task_cartographer(
                        m,
                        tid,
                        atoms,
                        s1_dir,
                        call_llm,
                        step1_effort="max",
                        cartographer_effort="xhigh",
                        repair_effort="max",
                        judge_effort="xhigh",
                        scenario_concurrency=scen_conc,
                        force=False,
                        original_total_atoms=len(atoms),
                    )
                    # Inline 1-pass self-heal for transient 0-shot / timeout scenarios
                    tdir_now = s1_dir / m / tid
                    bad_scens = _find_poisoned_scenarios(tdir_now)
                    if bad_scens:
                        print(
                            f"[STAGE1-HEAL {ch}#{slot_id}] {m}/{tid}: retrying {len(bad_scens)} "
                            f"0-shot/timeout scenario(s) at concurrency=1...",
                            flush=True,
                        )
                        for sp in bad_scens:
                            shutil.rmtree(sp, ignore_errors=True)
                        (tdir_now / "summary.json").unlink(missing_ok=True)
                        for rp in (tdir_now / "atoms").glob("*/result.json"):
                            try:
                                if json.loads(rp.read_text(encoding="utf-8")).get("status") not in {"PASS", "FAIL"}:
                                    rp.unlink(missing_ok=True)
                            except Exception:
                                rp.unlink(missing_ok=True)
                        async with heal_sem:
                            summary = await run_task_cartographer(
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
                    done_units += 1
                    sc = (summary or {}).get("status_counts") or {}
                    for k, v in sc.items():
                        tot_counts[k] += int(v)
                    print(
                        f"[STAGE1 {ch}#{slot_id}] DONE {m}/{tid} ({len(atoms)}a) in {time.monotonic()-t_start:.1f}s -> {sc} "
                        f"| progress={done_units}/{len(pending)} elapsed={time.monotonic()-t0:.0f}s",
                        flush=True,
                    )
                except Exception as exc:
                    done_units += 1
                    msg = f"{type(exc).__name__}: {exc}"[:200]
                    err_units.append((m, tid, msg))
                    print(
                        f"[STAGE1 {ch}#{slot_id}] ERR {m}/{tid}: {msg} "
                        f"| progress={done_units}/{len(pending)}",
                        flush=True,
                    )
                finally:
                    queue.task_done()

        await asyncio.gather(*(_slot(i + 1) for i in range(task_conc)))

    await asyncio.gather(*(_channel_worker(*cfg) for cfg in ch_cfgs))
    print(
        f"[STAGE1 COMPLETE] wall={time.monotonic()-t0:.1f}s units={done_units}/{len(pending)} "
        f"errs={len(err_units)} counts={dict(tot_counts)}",
        flush=True,
    )
    if err_units:
        print(f"[STAGE1 ERRS] {err_units}", flush=True)


async def run_stage2_multi(
    models: list[str],
    by_mt: dict[tuple[str, str], list[dict[str, Any]]],
    entries_by_model: dict[str, dict[str, str]],
    env: dict[str, str],
    ch_cfgs: list[tuple[str, int, float, int]],
    *,
    batch_size: int = 4,
    max_source_chars: int = 520000,
) -> None:
    bind_output_root(OUT_12M, judge_identity(env, [str(c[0]) for c in ch_cfgs]))
    t0 = time.monotonic()
    all_batches: list[tuple[str, str, list[dict[str, Any]]]] = []
    skipped_s1 = 0
    skipped_s2 = 0

    for m in models:
        s1_dir = OUT_12M / m / "stage1_route_a_v5"
        s2_dir = OUT_12M / m / "stage2_hybrid_v2"
        s2_dir.mkdir(parents=True, exist_ok=True)
        s1_decided = load_decided_stage1(s1_dir, m)
        entries = entries_by_model[m]

        work_by_tid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for (mm, tid), atoms in sorted(by_mt.items()):
            if mm != m or tid not in entries:
                continue
            verify_reused_source(OUT_12M, m, tid, Path(entries[tid]),
                                 judge_models={env[f"{c[0]}_MODEL"].strip() for c in ch_cfgs}, judge_effort="xhigh")
            for it in atoms:
                aid = it["atom_id"]
                if (tid, aid) in s1_decided:
                    skipped_s1 += 1
                    continue
                rf = s2_dir / m / tid / _safe(aid) / "result.json"
                if rf.is_file():
                    try:
                        d = json.loads(rf.read_text(encoding="utf-8"))
                        if d.get("status") in {"PASS", "FAIL", "UNKNOWN"} and not all(
                            s.get("unknown_reason") == "judge_error" for s in (d.get("slots") or [])
                        ):
                            skipped_s2 += 1
                            continue
                    except Exception:
                        pass
                work_by_tid[tid].append(it)

        for tid in sorted(work_by_tid, key=lambda t: (-len(work_by_tid[t]), t)):
            items = work_by_tid[tid]
            by_p: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for it in items:
                by_p[str(it.get("parent_id") or "")].append(it)
            cur: list[dict[str, Any]] = []
            for pid in sorted(by_p):
                for s_i in range(0, len(by_p[pid]), batch_size):
                    chunk = by_p[pid][s_i : s_i + batch_size]
                    if cur and len(cur) + len(chunk) > batch_size:
                        all_batches.append((m, tid, cur))
                        cur = []
                    cur.extend(chunk)
            if cur:
                all_batches.append((m, tid, cur))

    tot_atoms = sum(len(b) for _, _, b in all_batches)
    print(
        f"[STAGE2] models={models} pending_atoms={tot_atoms} across {len(all_batches)} batches "
        f"| skipped_s1_decided={skipped_s1} skipped_s2_existing={skipped_s2} "
        f"| total_api_conc={sum(c[1] for c in ch_cfgs)}",
        flush=True,
    )
    if not all_batches:
        return

    ch_cfgs = preflight_filter_channels(env, ch_cfgs)

    # Pre-flight Stage1 -> Stage2 evidence contract check
    s1_packs_present: dict[tuple[str, str], int] = {}
    for m, tid, _ in all_batches:
        if (m, tid) not in s1_packs_present:
            t_sc = OUT_12M / m / "stage1_route_a_v5" / m / tid / "scenarios"
            s1_packs_present[(m, tid)] = len(list(t_sc.glob("*/evidence_pack.json"))) if t_sc.is_dir() else 0
    with_s1 = sum(1 for v in s1_packs_present.values() if v > 0)
    print(
        f"[STAGE2-CONTRACT] verified Stage1 evidence_packs on {with_s1}/{len(s1_packs_present)} pending (model,task) pairs",
        flush=True,
    )
    if s1_packs_present and with_s1 == 0:
        raise RuntimeError(
            "[STAGE2-CONTRACT-ABORT] 0 Stage1 evidence_pack.json files found under expected ra_roots! "
            "Check stage1_route_a_v5/<model>/<tid>/scenarios path."
        )

    queue: asyncio.Queue[tuple[str, str, list[dict[str, Any]]]] = asyncio.Queue()
    for item in all_batches:
        queue.put_nowait(item)

    done_batches = 0
    totals: Counter[str] = Counter()
    contract_checked_atoms = 0
    contract_none_boot_atoms = 0
    contract_abort_err: str | None = None

    async def _channel_worker(ch: str, api_conc: int, rpm: float, batch_conc: int) -> None:
        nonlocal done_batches, contract_checked_atoms, contract_none_boot_atoms, contract_abort_err
        ch_broken = False
        consec_fatal = 0
        call_llm = make_channel_llm_caller(env, ch, api_concurrency=api_conc, max_rpm=rpm,
                                           record_root=OUT_12M / "_codex_calls")

        async def _slot(slot_id: int) -> None:
            nonlocal done_batches, contract_checked_atoms, contract_none_boot_atoms, contract_abort_err, ch_broken, consec_fatal
            while not ch_broken and contract_abort_err is None:
                try:
                    m, tid, batch = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                hp = Path(entries_by_model[m][tid])
                ra_roots = [OUT_12M / m / "stage1_route_a_v5"]
                s2_dir = OUT_12M / m / "stage2_hybrid_v2"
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
                    # Detect 402/ERROR_RETRY circuit breaker condition
                    if res and all(st == "ERROR_RETRY" for st in res.values()):
                        consec_fatal += 1
                        if consec_fatal >= 3:
                            ch_broken = True
                            print(
                                f"[CIRCUIT-BREAKER] Tripping {ch} after {consec_fatal} consecutive ERROR_RETRY batches; "
                                f"re-queueing ({m}/{tid}) to healthy channels.",
                                flush=True,
                            )
                            queue.put_nowait((m, tid, batch))
                            continue
                    else:
                        consec_fatal = 0

                    # Runtime Fail-Fast contract check on first 12 batches with Stage1 packs
                    if with_s1 > 0 and done_batches < 12 and s1_packs_present.get((m, tid), 0) > 0:
                        for it in batch:
                            rf = s2_dir / m / tid / _safe(it["atom_id"]) / "result.json"
                            if rf.is_file():
                                try:
                                    tier = (json.loads(rf.read_text(encoding="utf-8")).get("provenance") or {}).get("scenario_match_tier")
                                    contract_checked_atoms += 1
                                    if tier == "none_boot_only":
                                        contract_none_boot_atoms += 1
                                except Exception:
                                    pass
                        if contract_checked_atoms >= 15 and (contract_none_boot_atoms / contract_checked_atoms) >= 0.85:
                            contract_abort_err = (
                                f"[STAGE2-CONTRACT-ABORT] {contract_none_boot_atoms}/{contract_checked_atoms} "
                                f"early Stage2 atoms degraded to none_boot_only despite Stage1 evidence existing!"
                            )
                            print(contract_abort_err, flush=True)

                    for st in res.values():
                        totals[st] += 1
                    done_batches += 1
                    if done_batches % 10 == 0 or done_batches == len(all_batches):
                        print(
                            f"[STAGE2 {ch}#{slot_id}] batch {done_batches}/{len(all_batches)} ({m}/{tid}, {len(batch)}a) "
                            f"| totals={dict(totals)} | elapsed={time.monotonic()-t0:.0f}s",
                            flush=True,
                        )
                except Exception as exc:
                    done_batches += 1
                    totals["EXC"] += len(batch)
                    print(f"[STAGE2 {ch}#{slot_id}] ERR {m}/{tid}: {type(exc).__name__}: {exc}", flush=True)
                finally:
                    queue.task_done()

        await asyncio.gather(*(_slot(i + 1) for i in range(batch_conc)))

    await asyncio.gather(*(_channel_worker(*cfg) for cfg in ch_cfgs))
    if contract_abort_err:
        raise RuntimeError(contract_abort_err)
    print(
        f"[STAGE2 COMPLETE] wall={time.monotonic()-t0:.1f}s batches={done_batches}/{len(all_batches)} "
        f"totals={dict(totals)}",
        flush=True,
    )


import inspect
import key_pool_router as kpr  # noqa: E402


async def run_overlapped_pipeline(
    models: list[str],
    by_mt: dict[tuple[str, str], list[dict[str, Any]]],
    env: dict[str, str],
    *,
    task_concurrency: int = 16,
    max_chromium: int = MAX_GLOBAL_CHROMIUM,
    s2_concurrency: int = 12,
    batch_size: int = 4,
    max_source_chars: int = 520000,
    telemetry_file: Path | None = None,
    skip_stage2: bool = False,
) -> None:
    """Opt-in overlapped Stage 1 + Stage 2 pipeline backed by KeyPoolRouter.

    Keeps official final-round effort defaults (max/xhigh) while overlapping
    Stage 1 LLM planning/judging, bounded Chromium execution, and background
    Stage 2 unlocking as each Stage 1 task completes.
    """
    ch_ids = kpr.discover_channels(env)
    init_states = kpr.preflight_probe_channels(env, ch_ids)
    router = kpr.KeyPoolRouter(env, ch_ids, init_states, telemetry_file=telemetry_file)
    call_llm = router.make_callable()
    pool_models = sorted({env[f"{ch}_MODEL"].strip() for ch in ch_ids})
    if not pool_models or not all(pool_models):
        raise ValueError("No named judge for the routing pool")
    call_llm._judge_model = pool_models[0] if len(pool_models) == 1 else "pool:" + json.dumps(pool_models)
    supports_bsem = "browser_sem" in inspect.signature(run_task_cartographer).parameters

    t0 = time.monotonic()
    pending_s1: list[tuple[str, str]] = []
    done_s1_existing: list[tuple[str, str]] = []
    for (m, tid) in sorted(by_mt):
        verify_reused_source(OUT_12M, m, tid, Path(by_mt[m, tid][0]["models"][m]),
                             judge_models={call_llm._judge_model}, judge_effort="xhigh")
        tdir = OUT_12M / m / "stage1_route_a_v5" / m / tid
        if (tdir / "summary.json").is_file() and len(_find_poisoned_scenarios(tdir)) == 0:
            done_s1_existing.append((m, tid))
        else:
            pending_s1.append((m, tid))
    pending_s1.sort(key=lambda mt: (-len(by_mt[mt]), mt[0], mt[1]))

    s1_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    for mt in pending_s1:
        s1_queue.put_nowait(mt)

    s2_queue: asyncio.Queue[tuple[str, str, list[dict[str, Any]]] | None] = asyncio.Queue()
    s2_enqueued = 0
    s2_done = 0
    s2_totals: Counter[str] = Counter()

    def _enqueue_s2(m: str, tid: str) -> int:
        nonlocal s2_enqueued
        if skip_stage2:
            return 0
        s1_dir = OUT_12M / m / "stage1_route_a_v5"
        s2_dir = OUT_12M / m / "stage2_hybrid_v2"
        s1_dec = load_decided_stage1(s1_dir, m)
        todo: list[dict[str, Any]] = []
        for it in by_mt.get((m, tid), []):
            aid = it["atom_id"]
            if (tid, aid) in s1_dec:
                continue
            rf = s2_dir / m / tid / _safe(aid) / "result.json"
            if rf.is_file():
                continue
            todo.append(it)
        if not todo:
            return 0
        added = 0
        for i in range(0, len(todo), batch_size):
            s2_queue.put_nowait((m, tid, todo[i : i + batch_size]))
            s2_enqueued += 1
            added += 1
        router.s2_total_batches = s2_enqueued
        return added

    for (m, tid) in done_s1_existing:
        _enqueue_s2(m, tid)

    router.phase = "stage1"
    router.total = len(pending_s1)
    router.flush(force=True)

    browser_sem = asyncio.Semaphore(max(1, int(max_chromium)))
    done_tasks = 0

    async def _s2_worker(slot_id: int) -> None:
        nonlocal s2_done
        while True:
            item = await s2_queue.get()
            if item is None:
                s2_queue.task_done()
                return
            m, tid, batch = item
            hp = Path((batch[0].get("models") or {}).get(m) or "")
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
            except Exception as exc:
                print(f"[STAGE2-OVERLAP #{slot_id}] ERR {m}/{tid}: {exc}", flush=True)
            finally:
                s2_done += 1
                router.s2_done_batches = s2_done
                router.flush()
                s2_queue.task_done()

    async def _s1_worker(slot_id: int) -> None:
        nonlocal done_tasks
        while True:
            try:
                m, tid = s1_queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            atoms = by_mt[(m, tid)]
            s1_dir = OUT_12M / m / "stage1_route_a_v5"
            s1_dir.mkdir(parents=True, exist_ok=True)
            extra_kw: dict[str, Any] = {"browser_sem": browser_sem} if supports_bsem else {}
            try:
                await run_task_cartographer(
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
                    **extra_kw,
                )
                _enqueue_s2(m, tid)
            except Exception as exc:
                print(f"[STAGE1-OVERLAP #{slot_id}] ERR {m}/{tid}: {exc}", flush=True)
            finally:
                done_tasks += 1
                router.done = done_tasks
                router.flush()
                s1_queue.task_done()

    s2_tasks = [] if skip_stage2 else [asyncio.create_task(_s2_worker(i + 1)) for i in range(max(1, s2_concurrency))]
    if pending_s1:
        await asyncio.gather(*(_s1_worker(i + 1) for i in range(max(1, task_concurrency))))
    if not skip_stage2:
        router.phase = "stage2"
        router.flush(force=True)
        for _ in s2_tasks:
            s2_queue.put_nowait(None)
        await asyncio.gather(*s2_tasks)
    router.phase = "completed"
    router.flush(force=True)
    print(
        f"[OVERLAP COMPLETE] wall={time.monotonic()-t0:.1f}s s1={done_tasks}/{len(pending_s1)} "
        f"s2={s2_done}/{s2_enqueued} s2_totals={dict(s2_totals)}",
        flush=True,
    )


async def main_async(args: argparse.Namespace) -> int:
    t_all = time.monotonic()
    env = load_env(ENV_FILE)
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    rows = json.loads(V31_MANIFEST.read_text(encoding="utf-8"))
    official_tids = {r["task_id"] for r in rows}

    entries_by_model: dict[str, dict[str, str]] = {}
    by_mt: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for m in models:
        (OUT_12M / m / "stage1_route_a_v5").mkdir(parents=True, exist_ok=True)
        (OUT_12M / m / "stage2_hybrid_v2").mkdir(parents=True, exist_ok=True)
        entries = discover_model_entries(RUNS_17M, model_name=m)
        if m == "gemini3.8":
            u30_dir = RUNS_17M / "gemini3.8/u_30_drop_circuit_fps_3d_yuchenli"
            if u30_dir.is_dir() and "U030" not in entries:
                u30_cands = game_html_files(u30_dir)
                if u30_cands:
                    # Choose highest checkpoint / final index.html
                    chosen = max(u30_cands, key=lambda p: (
                        "final" in p.relative_to(u30_dir).parts, html_entry_rank(p.relative_to(u30_dir))
                    ))
                    entries["U030"] = str(chosen)
                    print(f"[{m}] Injected manual task U030 -> {entries['U030']}", flush=True)
            t165_entry = RUNS_17M / "gemini3.8/T165_830_165_paperfold_courier_3d_gemini-3.8-flash/builds/001-geminicli-gemini-3-8-flash/checkpoints/cp6/game/index.html"
            if t165_entry.is_file() and "T165" not in entries:
                entries["T165"] = str(t165_entry)
                print(f"[{m}] Injected manual task T165 -> {entries['T165']}", flush=True)
        entries_by_model[m] = entries
        injected = inject_model_entries(rows, m, entries)
        cov_tids = sorted(set(entries) & official_tids)
        miss_tids = sorted(official_tids - set(entries))
        for r in rows:
            if r["task_id"] in entries:
                by_mt[(m, r["task_id"])].append(r)
        cov_atoms = sum(len(by_mt[(m, t)]) for t in cov_tids)
        print(
            f"=== DISCOVERED {m}: {len(cov_tids)}/65 tasks ({cov_atoms}/{len(rows)} atoms, injected={injected}) "
            f"| missing={len(miss_tids)} ===",
            flush=True,
        )

    # 3 channels (CH1-CH3 only, CH4 disabled per user request) -> 15 + 15 + 15 = 45 API concurrency
    # Stage 1: 12 concurrent tasks x 2 scenarios = up to 24 Chromium contexts (safe on 15 cores)
    s1_cfgs = [
        ("CH1", 15, 0.0, 4, 2),
        ("CH2", 15, 0.0, 4, 2),
        ("CH3", 15, 0.0, 4, 2),
    ]
    # Stage 2: 24 concurrent batches x 2 parallel judge slots -> saturates all 45 API slots
    s2_cfgs = [
        ("CH1", 15, 0.0, 8),
        ("CH2", 15, 0.0, 8),
        ("CH3", 15, 0.0, 8),
    ]

    if getattr(args, "overlap_pipeline", False) and not args.stage2_only:
        telem_path = Path(args.telemetry_file) if getattr(args, "telemetry_file", "") else (OUT_12M / "eval_monitor" / "live_channel_stats.json")
        await run_overlapped_pipeline(
            models,
            by_mt,
            env,
            task_concurrency=int(getattr(args, "task_concurrency", 16)),
            max_chromium=int(getattr(args, "max_chromium", MAX_GLOBAL_CHROMIUM)),
            s2_concurrency=int(getattr(args, "s2_concurrency", 12)),
            telemetry_file=telem_path,
            skip_stage2=bool(args.stage1_only),
        )
    else:
        if not args.stage2_only:
            await run_stage1_multi(by_mt, env, s1_cfgs, max_chromium=int(getattr(args, "max_chromium", MAX_GLOBAL_CHROMIUM)))

        if not args.stage1_only:
            await run_stage2_multi(
                models,
                by_mt,
                entries_by_model,
                env,
                s2_cfgs,
                batch_size=4,
                max_source_chars=520000,
            )

    print(f"=== ALL DONE for {models} in {time.monotonic()-t_all:.1f}s ===", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="Comma-separated model names, e.g. mimov2.6,longcat")
    ap.add_argument("--stage1-only", action="store_true")
    ap.add_argument("--stage2-only", action="store_true")
    ap.add_argument("--overlap-pipeline", action="store_true", help="Opt-in KeyPoolRouter + overlapped S1/S2 pipeline")
    ap.add_argument("--task-concurrency", type=int, default=16)
    ap.add_argument("--max-chromium", type=int, default=MAX_GLOBAL_CHROMIUM)
    ap.add_argument("--s2-concurrency", type=int, default=12)
    ap.add_argument("--telemetry-file", default="")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
