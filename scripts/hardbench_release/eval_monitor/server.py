#!/usr/bin/env python3
"""HardBench-Core v3.1 Web Evaluation Progress Monitor & Concurrency Controller.

Runs on http://127.0.0.1:8765 (FastAPI + Uvicorn).
Provides:
  - Live model evaluation progress & IRT-DW2 leaderboard (Stage 1 + Stage 2 + Evidence Health)
  - Active jobs monitor (both web-launched and CLI-launched) with real-time
    concurrency utilization, per-channel activity, throughput, and ETA
  - System telemetry (CPU load, active Chromium processes, 429/timeout error counts)
  - Dynamic concurrency configuration panel (CH1-CH4 enable, api_conc, s1_task_conc, s2_batch_conc)
  - One-click launcher for new model packages or UNKNOWN re-unlock optimization
  - Live log viewer
"""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
import uvicorn

SCRIPT_DIR = Path(__file__).resolve().parent
RELEASE_DIR = SCRIPT_DIR.parent
OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
BASE_5M = Path(os.environ.get("HARDBENCH_BASE_5M", "./eval_results_5models"))
RUNS_17M = Path(os.environ.get("HARDBENCH_RUNS_17M", "./runs_17models"))
LOGS_DIR = Path(os.environ.get("HARDBENCH_LOGS_DIR", str(OUT_12M / "_logs")))
MONITOR_DIR = Path(os.environ.get("HARDBENCH_MONITOR_DIR", str(OUT_12M / "eval_monitor")))
STATE_DIR = MONITOR_DIR / "_monitor_state"
CONC_FILE = MONITOR_DIR / "concurrency_config.json"
TELEMETRY_FILE = MONITOR_DIR / "live_channel_stats.json"
V31_MANIFEST = Path(os.environ.get("HARDBENCH_V31_MANIFEST", str(OUT_12M / "hardbench_frozen_AG_V3_H4_IRT_DW2.json")))
ENV_FILE = Path(os.environ.get("HARDBENCH_ENV_FILE", str(BASE_5M / ".channels_local.env")))
PYTHON_BIN = os.environ.get("HARDBENCH_PYTHON_BIN", sys.executable)

sys.path.insert(0, str(RELEASE_DIR))
sys.path.insert(0, str(SCRIPT_DIR))
import score_model_irt_dw2 as S  # noqa: E402
import run_managed_eval_v31 as ME  # noqa: E402
from codex_llm_caller import (  # noqa: E402
    TRANSPORT as CODEX_TRANSPORT,
    channel_transport,
    codex_login_problem,
    root_judge,
)


def _codex_label(model: str) -> str:
    return f"{model or 'gpt-6.1-terra'} · Codex订阅"

app = FastAPI(title="HardBench-Core v3.1 Eval Monitor")

_MANIFEST_CACHE: list[dict[str, Any]] | None = None
_MODEL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def get_manifest() -> list[dict[str, Any]]:
    global _MANIFEST_CACHE
    if _MANIFEST_CACHE is None:
        _MANIFEST_CACHE = json.loads(V31_MANIFEST.read_text(encoding="utf-8"))
    return _MANIFEST_CACHE


def default_conc_config() -> dict[str, Any]:
    return {
        "channels": {
            "CH1": {"enabled": True, "api_conc": 15, "rpm": 0.0, "s1_task_conc": 2, "s1_scen_conc": 1, "s2_batch_conc": 8},
            "CH2": {"enabled": True, "api_conc": 15, "rpm": 0.0, "s1_task_conc": 2, "s1_scen_conc": 1, "s2_batch_conc": 8},
            "CH3": {"enabled": True, "api_conc": 15, "rpm": 0.0, "s1_task_conc": 2, "s1_scen_conc": 1, "s2_batch_conc": 8},
            "CH4": {"enabled": False, "api_conc": 8, "rpm": 42.0, "s1_task_conc": 1, "s1_scen_conc": 1, "s2_batch_conc": 4},
        },
        "batch_size": 4,
        "max_source_chars": 520000,
    }


def load_live_channel_telemetry() -> dict[str, Any]:
    """Load optional live per-key concurrency telemetry emitted by KeyPoolRouter."""
    if TELEMETRY_FILE.is_file():
        try:
            d = json.loads(TELEMETRY_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def load_conc_config() -> dict[str, Any]:
    if CONC_FILE.is_file():
        try:
            return json.loads(CONC_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    cfg = default_conc_config()
    CONC_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONC_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def load_channel_meta() -> dict[str, dict[str, str]]:
    meta: dict[str, dict[str, str]] = {}
    if not ENV_FILE.is_file():
        return meta
    raw: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        raw[k.strip()] = v.strip().strip('"').strip("'")
    for ch in ("CH1", "CH2", "CH3", "CH4"):
        if channel_transport(raw, ch) == CODEX_TRANSPORT:
            meta[ch] = {
                "transport": CODEX_TRANSPORT,
                "base_url": "codex-cli",
                "model": _codex_label(raw.get(f"{ch}_MODEL", "")),
                "has_key": "false",
            }
        elif f"{ch}_API_KEY" in raw:
            meta[ch] = {
                "transport": "openai",
                "base_url": raw.get(f"{ch}_BASE_URL", ""),
                "model": raw.get(f"{ch}_MODEL", ""),
                "has_key": "true",
            }
    return meta


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def get_system_metrics() -> dict[str, Any]:
    load1, load5, load15 = os.getloadavg()
    cpu_cnt = os.cpu_count() or 1
    chromium_cnt = 0
    eval_procs: list[dict[str, Any]] = []
    try:
        out = subprocess.check_output(["/bin/ps", "-axo", "pid,pcpu,pmem,etime,command"], text=True, timeout=3)
        for line in out.splitlines()[1:]:
            parts = line.strip().split(None, 4)
            if len(parts) < 5:
                continue
            pid_s, pcpu, pmem, etime, cmd = parts
            low = cmd.lower()
            if "chromium" in low or "chrome for testing" in low or "chrome-headless-shell" in low:
                chromium_cnt += 1
            if ("run_pair_20261210" in cmd or "run_multi_models_4ch" in cmd or "run_new_model_4ch" in cmd or "run_managed_eval_v31" in cmd or "run_fix_all_affected_s2" in cmd or "run_all_models_full_opt" in cmd or "run_3models_45c" in cmd or "run_recover_all_timeouts" in cmd) and "ps -axo" not in cmd and "/bin/zsh" not in cmd and "/bin/sh" not in cmd:
                eval_procs.append({
                    "pid": int(pid_s),
                    "cpu_pct": float(pcpu),
                    "mem_pct": float(pmem),
                    "etime": etime,
                    "cmd": cmd[:240],
                })
    except Exception:
        pass
    api_conns = 0
    if eval_procs:
        try:
            pids_arg = ",".join(str(p["pid"]) for p in eval_procs)
            lout = subprocess.check_output(
                ["/usr/sbin/lsof", "-nP", "-a", "-p", pids_arg, "-iTCP:443", "-sTCP:ESTABLISHED"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            api_conns = max(0, len([ln for ln in lout.splitlines()[1:] if "ESTABLISHED" in ln]))
        except Exception:
            api_conns = 0
    return {
        "cpu_cores": cpu_cnt,
        "load_1m": round(load1, 2),
        "load_5m": round(load5, 2),
        "load_pct": round(min(100.0, load1 / cpu_cnt * 100.0), 1),
        "chromium_procs": chromium_cnt,
        "eval_procs": eval_procs,
        "api_conns": api_conns,
    }


def parse_log_progress(log_path: Path) -> dict[str, Any]:
    """Parse Stage 1 / Stage 2 progress, per-channel activity, error counts, and ETA from a log file."""
    info: dict[str, Any] = {
        "log_name": log_path.name,
        "log_path": str(log_path),
        "mtime": log_path.stat().st_mtime if log_path.is_file() else 0,
        "size_bytes": log_path.stat().st_size if log_path.is_file() else 0,
        "phase": "unknown",
        "done": 0,
        "total": 0,
        "pct": 0.0,
        "elapsed_s": 0.0,
        "eta_s": None,
        "rate_per_min": 0.0,
        "total_api_conc": 0,
        "channel_hits": {"CH1": 0, "CH2": 0, "CH3": 0, "CH4": 0},
        "channel_slots_seen": {"CH1": [], "CH2": [], "CH3": [], "CH4": []},
        "err_timeout": 0,
        "err_429": 0,
        "err_other": 0,
        "totals": {},
        "completed": False,
        "models": [],
        "last_line": "",
    }
    if not log_path.is_file():
        return info
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return info
    lines = text.splitlines()
    if not lines:
        return info
    info["last_line"] = lines[-1][:220]

    ch_slots: dict[str, set[int]] = {c: set() for c in ("CH1", "CH2", "CH3", "CH4")}
    prog_points: list[tuple[int, float]] = []
    for ln in lines:
        if "=== ALL DONE" in ln or "=== OPT ALL DONE" in ln or "=== MANAGED EVAL DONE" in ln:
            info["completed"] = True
        m_conc = re.search(r"total_api_conc=(\d+)", ln)
        if m_conc:
            info["total_api_conc"] = int(m_conc.group(1))
        m_mod = re.search(r"models=\[([^\]]+)\]", ln)
        if m_mod:
            info["models"] = [x.strip().strip("'\"") for x in m_mod.group(1).split(",") if x.strip()]
        m_s2_init = re.search(r"\[STAGE2\].*pending_atoms=(\d+) across (\d+) batches", ln)
        if m_s2_init:
            info["phase"] = "stage2"
            info["total"] = int(m_s2_init.group(2))
            info["done"] = 0
            prog_points.clear()
        m_s1_init = re.search(r"\[STAGE1\].*pending_(?:units|tasks)=(\d+)", ln)
        if m_s1_init:
            info["phase"] = "stage1"
            info["total"] = int(m_s1_init.group(1))
            info["done"] = 0
            prog_points.clear()

        m_s2_prog = re.search(r"\[STAGE2 (CH\d)#(\d+)\] batch (\d+)/(\d+).*totals=(\{[^}]+\}).*elapsed=(\d+)s", ln)
        if m_s2_prog:
            ch, sl, d, t, tots, el = m_s2_prog.groups()
            info["phase"] = "stage2"
            info["done"] = int(d)
            info["total"] = int(t)
            info["elapsed_s"] = float(el)
            prog_points.append((int(d), float(el)))
            info["channel_hits"][ch] = info["channel_hits"].get(ch, 0) + 1
            ch_slots.setdefault(ch, set()).add(int(sl))
            try:
                info["totals"] = json.loads(tots.replace("'", '"'))
            except Exception:
                pass

        m_s1_prog = re.search(r"\[STAGE1 (CH\d)#(\d+)\] (?:DONE|ERR).*progress=(\d+)/(\d+)(?: elapsed=(\d+)s)?", ln)
        if m_s1_prog:
            ch, sl, d, t, el = m_s1_prog.groups()
            info["phase"] = "stage1"
            info["done"] = int(d)
            info["total"] = int(t)
            if el:
                info["elapsed_s"] = float(el)
                prog_points.append((int(d), float(el)))
            info["channel_hits"][ch] = info["channel_hits"].get(ch, 0) + 1
            ch_slots.setdefault(ch, set()).add(int(sl))

        m_s2_done = re.search(r"\[STAGE2 COMPLETE\] wall=([\d.]+)s batches=(\d+)/(\d+) totals=(\{[^}]+\})", ln)
        if m_s2_done:
            info["phase"] = "stage2_done"
            info["elapsed_s"] = float(m_s2_done.group(1))
            info["done"] = int(m_s2_done.group(2))
            info["total"] = int(m_s2_done.group(3))
            try:
                info["totals"] = json.loads(m_s2_done.group(4).replace("'", '"'))
            except Exception:
                pass

        if "TimeoutError" in ln or "timed out" in ln:
            info["err_timeout"] += 1
        elif "HTTP 429" in ln or "rate_limited" in ln:
            info["err_429"] += 1
        elif "[LLM-ERR]" in ln or "[LLM-HTTP-ERR]" in ln:
            info["err_other"] += 1

    for ch, sset in ch_slots.items():
        info["channel_slots_seen"][ch] = sorted(sset)

    if info["total"] > 0:
        info["pct"] = round(info["done"] / info["total"] * 100.0, 1)
    if info["done"] > 0 and info["elapsed_s"] > 0:
        # Prefer sliding-window recent rate (last 6 checkpoints) when available for responsive ETA
        rate = info["done"] / info["elapsed_s"]
        if len(prog_points) >= 3:
            p_old = prog_points[max(0, len(prog_points) - 6)]
            p_new = prog_points[-1]
            dd = p_new[0] - p_old[0]
            dt = p_new[1] - p_old[1]
            if dd > 0 and dt > 10:
                rate = dd / dt
        info["rate_per_min"] = round(rate * 60.0, 2)
        rem = max(0, info["total"] - info["done"])
        info["eta_s"] = round(rem / rate, 1) if (rem > 0 and not info["completed"]) else 0.0
    return info


def scan_model_eval(model: str, manifest: list[dict[str, Any]]) -> dict[str, Any]:
    s1_dir = OUT_12M / model / "stage1_route_a_v5" / model
    s2_dir = OUT_12M / model / "stage2_hybrid_v2" / model

    # Quick cache key based on directory mtime
    mtime = 0.0
    for d in (s1_dir, s2_dir):
        if d.exists():
            mtime = max(mtime, d.stat().st_mtime)
    now = time.time()
    cached = _MODEL_CACHE.get(model)
    if cached and (now - cached[0] < 4.0):
        return cached[1]

    s1_tasks = {d.name for d in s1_dir.iterdir() if d.is_dir()} if s1_dir.exists() else set()
    s1_done_tasks = {d.name for d in s1_dir.iterdir() if d.is_dir() and (d / "summary.json").is_file()} if s1_dir.exists() else set()

    s1: dict[str, dict[str, Any]] = {}
    if s1_dir.exists():
        for p in s1_dir.glob("*/atoms/*/result.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                s1[d.get("atom_id") or p.parent.name] = d
            except Exception:
                pass

    s2: dict[str, dict[str, Any]] = {}
    s2_exact_tier = 0
    s2_with_shots = 0
    if s2_dir.exists():
        for p in s2_dir.glob("*/*/result.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                s2[d.get("atom_id") or p.parent.name] = d
                prov = d.get("provenance") or {}
                if prov.get("scenario_match_tier") == "exact_or_parent":
                    s2_exact_tier += 1
                if (prov.get("attached_shots_count") or 0) > 0:
                    s2_with_shots += 1
            except Exception:
                pass

    verdicts: list[str] = []
    cnt: Counter[str] = Counter()
    unk_reasons: Counter[str] = Counter()
    s1_dec = 0
    for r in manifest:
        tid, aid = r["task_id"], r["atom_id"]
        if tid not in s1_tasks:
            verdicts.append("SKIP_MISSING_TASK")
            continue
        v1 = (s1.get(aid) or {}).get("status")
        v2 = (s2.get(aid) or {}).get("status")
        if v1 in {"PASS", "FAIL"}:
            st = v1
            s1_dec += 1
        elif v2 in {"PASS", "FAIL"}:
            st = v2
        else:
            st = "UNKNOWN"
            if aid in s2:
                unk_reasons[str(s2[aid].get("reason") or "unknown")] += 1
            else:
                unk_reasons["pending_s2"] += 1
        verdicts.append(st)
        cnt[st] += 1

    reg = float(manifest[0].get("irt_calibration_reg", 0.50))
    sc = S.score_from_frozen(manifest, verdicts, reg=reg)
    res = {
        "model": model,
        "source": "live_dir",
        "tasks_total": len(s1_tasks),
        "s1_done_tasks": len(s1_done_tasks),
        "s1_atoms": len(s1),
        "s1_decided": s1_dec,
        "s2_atoms": len(s2),
        "s2_exact_tier_pct": round(s2_exact_tier / max(1, len(s2)) * 100.0, 1),
        "s2_with_shots_pct": round(s2_with_shots / max(1, len(s2)) * 100.0, 1),
        "pass": cnt["PASS"],
        "fail": cnt["FAIL"],
        "unknown": cnt["UNKNOWN"],
        "decided_pct": round(sc["decided_pct"], 1),
        "irt_dw2_pct": round(sc["irt_dw2_pct"], 1),
        "raw_dw2_pct": round(sc["raw_dw2_pct"], 1),
        "theta": round(sc["theta"], 3),
        "unk_reasons": dict(unk_reasons.most_common(4)),
    }
    _MODEL_CACHE[model] = (now, res)
    return res


def get_frozen_17m_scores(manifest: list[dict[str, Any]]) -> list[dict[str, Any]]:
    models = sorted(manifest[0]["verdicts_17m_v5_h2"].keys())
    reg = float(manifest[0].get("irt_calibration_reg", 0.50))
    out = []
    for m in models:
        vm = [r["verdicts_17m_v5_h2"][m] for r in manifest]
        c = Counter(vm)
        sc = S.score_from_frozen(manifest, vm, reg=reg)
        out.append({
            "model": m,
            "source": "frozen_17m",
            "tasks_total": 65,
            "s1_done_tasks": 65,
            "s1_atoms": len(manifest),
            "s1_decided": 0,
            "s2_atoms": len(manifest),
            "s2_exact_tier_pct": None,
            "s2_with_shots_pct": None,
            "pass": c["PASS"],
            "fail": c["FAIL"],
            "unknown": c["UNKNOWN"],
            "decided_pct": round(sc["decided_pct"], 1),
            "irt_dw2_pct": round(sc["irt_dw2_pct"], 1),
            "raw_dw2_pct": round(sc["raw_dw2_pct"], 1),
            "theta": round(sc["theta"], 3),
            "unk_reasons": {},
        })
    return out


@app.get("/api/overview")
def api_overview() -> dict[str, Any]:
    manifest = get_manifest()
    judge = root_judge(OUT_12M) or {"transport": "openai"}
    # The frozen leaderboard was judged by another judge: a Codex results root ranks only its own models.
    frozen = [] if judge.get("transport") == CODEX_TRANSPORT else get_frozen_17m_scores(manifest)
    frozen_names = {x["model"] for x in frozen}
    live_models: list[dict[str, Any]] = []
    for d in sorted(OUT_12M.iterdir()):
        if not d.is_dir() or d.name.startswith("_") or d.name in {"eval_monitor", "__pycache__"} or d.name in frozen_names:
            continue
        if (d / "stage1_route_a_v5").is_dir() or (d / "stage2_hybrid_v2").is_dir():
            live_models.append(scan_model_eval(d.name, manifest))
    all_models = live_models + frozen
    all_models.sort(key=lambda x: -x["irt_dw2_pct"])
    return {
        "timestamp": time.time(),
        "manifest_atoms": len(manifest),
        "manifest_tasks": len({r["task_id"] for r in manifest}),
        "live_models": sorted(live_models, key=lambda x: -x["irt_dw2_pct"]),
        "leaderboard": all_models,
        "judge": judge,
    }


@app.get("/api/jobs")
def api_jobs() -> dict[str, Any]:
    sys_m = get_system_metrics()
    cfg = load_conc_config()
    ch_meta = load_channel_meta()

    # 1. Managed jobs from _monitor_state
    managed: list[dict[str, Any]] = []
    managed_logs: set[str] = set()
    if STATE_DIR.is_dir():
        for sf in sorted(STATE_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:15]:
            try:
                st = json.loads(sf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if st.get("status") == "running" and not _pid_alive(int(st.get("pid") or 0)):
                st["status"] = "stopped_or_exited"
            lf = Path(st.get("log_file") or "")
            if lf.is_file():
                managed_logs.add(lf.name)
                st["progress"] = parse_log_progress(lf)
            managed.append(st)

    # 2. Recent logs in _logs/ (including CLI-launched runs)
    recent_logs: list[dict[str, Any]] = []
    if LOGS_DIR.is_dir():
        log_files = [
            p for p in sorted(LOGS_DIR.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
            if p.name != "eval_monitor_web.log"
        ][:12]
        for lf in log_files:
            prog = parse_log_progress(lf)
            age_s = time.time() - prog["mtime"]
            prog["is_active"] = (not prog["completed"]) and (prog["phase"] in {"stage1", "stage2"}) and (
                age_s < 180 or (len(sys_m["eval_procs"]) > 0 and age_s < 600)
            )
            prog["age_s"] = round(age_s, 1)
            prog["managed"] = lf.name in managed_logs
            recent_logs.append(prog)

    # Compute overall concurrency utilization (prefer real live HTTPS connections via lsof)
    enabled_api_conc = sum(
        int(c.get("api_conc", 0))
        for c in (cfg.get("channels") or {}).values()
        if c.get("enabled")
    )
    active_log = next((x for x in recent_logs if x["is_active"]), None)
    util_pct = 0.0
    active_slots_est = 0
    live_conns = int(sys_m.get("api_conns") or 0)
    if sys_m["eval_procs"]:
        if live_conns > 0:
            active_slots_est = min(enabled_api_conc, live_conns)
            util_pct = round(min(100.0, active_slots_est / max(1, enabled_api_conc) * 100.0), 1)
        elif active_log:
            active_conc = active_log["total_api_conc"] or enabled_api_conc
            rem = max(1, active_log["total"] - active_log["done"]) if active_log["total"] > 0 else active_conc
            if active_log["phase"] == "stage2":
                s2_cap = sum(int(c.get("s2_batch_conc", 8)) for c in (cfg.get("channels") or {}).values() if c.get("enabled")) * 2
                active_slots_est = min(active_conc, max(2, min(s2_cap, rem * 2)))
                util_pct = round(min(100.0, active_slots_est / max(1, enabled_api_conc) * 100.0), 1)
            elif active_log["phase"] == "stage1":
                s1_cap = sum(int(c.get("s1_task_conc", 2)) for c in (cfg.get("channels") or {}).values() if c.get("enabled")) * 4
                active_slots_est = min(active_conc, min(s1_cap, rem * 4))
                util_pct = round(min(100.0, active_slots_est / max(1, enabled_api_conc) * 100.0), 1)

    return {
        "timestamp": time.time(),
        "system": sys_m,
        "concurrency": cfg,
        "channel_meta": ch_meta,
        "live_channel_telemetry": load_live_channel_telemetry(),
        "configured_api_conc": enabled_api_conc,
        "active_slots_est": active_slots_est,
        "concurrency_util_pct": util_pct,
        "managed_jobs": managed,
        "recent_logs": recent_logs,
    }


@app.get("/api/packages")
def api_packages() -> dict[str, Any]:
    manifest = get_manifest()
    official_tids = {r["task_id"] for r in manifest}
    pkgs: list[dict[str, Any]] = []
    if RUNS_17M.is_dir():
        for d in sorted(RUNS_17M.iterdir()):
            if not d.is_dir() or d.name.startswith("."):
                continue
            entries = ME.discover_package_entries(d)
            cov = len(set(entries) & official_tids)
            if cov == 0:
                continue
            pkgs.append({
                "name": d.name,
                "path": str(d),
                "covered_tasks": cov,
                "total_found": len(entries),
                "has_manifest_csv": (d / "manifest.csv").is_file(),
            })
    pkgs.sort(key=lambda x: (-x["covered_tasks"], x["name"]))
    return {"packages": pkgs}


@app.get("/api/concurrency")
def api_get_concurrency() -> dict[str, Any]:
    return {"config": load_conc_config(), "channel_meta": load_channel_meta()}


class ConcurrencyUpdate(BaseModel):
    channels: dict[str, dict[str, Any]]
    batch_size: int = 4
    max_source_chars: int = 520000


@app.post("/api/concurrency")
def api_set_concurrency(body: ConcurrencyUpdate) -> dict[str, Any]:
    cfg = body.model_dump()
    CONC_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONC_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "config": cfg}


class LaunchRequest(BaseModel):
    model: str
    package_dir: str
    mode: str = "full"
    tasks: str = ""


@app.post("/api/launch")
def api_launch(req: LaunchRequest) -> dict[str, Any]:
    model = re.sub(r"[^A-Za-z0-9._-]+", "_", req.model.strip())
    if not model:
        raise HTTPException(status_code=400, detail="Invalid model name")
    pkg_str = req.package_dir.strip()
    if pkg_str != "__AUTO__":
        pkg = Path(pkg_str)
        if not pkg.is_dir():
            raise HTTPException(status_code=400, detail=f"Package directory not found: {pkg}")
    if req.mode not in {"full", "stage1-only", "stage2-only", "stage2-reunlock", "s1s2-recover"}:
        raise HTTPException(status_code=400, detail="Invalid mode")

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    tasks_clean = ",".join(t.strip() for t in req.tasks.split(",") if t.strip())
    tag = f"{req.mode}_{tasks_clean.replace(',', '_')[:24]}" if tasks_clean else req.mode
    job_id = f"{model}_{tag}_{ts}"
    log_file = LOGS_DIR / f"web_{job_id}.log"

    cmd = [
        PYTHON_BIN,
        "-u",
        str(SCRIPT_DIR / "run_managed_eval_v31.py"),
        "--model", model,
        "--package-dir", pkg_str,
        "--mode", req.mode,
        "--job-id", job_id,
        "--log-file", str(log_file),
    ]
    if tasks_clean:
        cmd.extend(["--tasks", tasks_clean])
    env = os.environ.copy()
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + env.get("PATH", "")
    fh = log_file.open("w", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    return {"ok": True, "job_id": job_id, "pid": proc.pid, "log_file": str(log_file)}


@app.post("/api/jobs/{pid}/stop")
def api_stop_job(pid: int) -> dict[str, Any]:
    if pid <= 1:
        raise HTTPException(status_code=400, detail="Invalid PID")
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "stopped_pid": pid}


@app.get("/api/logs/{log_name}")
def api_read_log(log_name: str, tail: int = 120) -> dict[str, Any]:
    safe_name = Path(log_name).name
    lp = LOGS_DIR / safe_name
    if not lp.is_file():
        raise HTTPException(status_code=404, detail="Log not found")
    lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"log_name": safe_name, "total_lines": len(lines), "lines": lines[-max(10, min(500, tail)):]}


@app.get("/api/channels/probe")
def api_probe_channels() -> dict[str, Any]:
    """Live probe CH1-CH4 endpoints (tiny 4-token ping) to verify latency and quota health."""
    import urllib.request, urllib.error
    raw: dict[str, str] = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                raw[k.strip()] = v.strip().strip('"').strip("'")
    results: dict[str, Any] = {}
    for ch in ("CH1", "CH2", "CH3", "CH4"):
        if channel_transport(raw, ch) == CODEX_TRANSPORT:
            # Subscription channel: check the login only; a ping request would spend quota.
            t0 = time.monotonic()
            problem = codex_login_problem(raw.get(f"{ch}_CODEX_BIN", "").strip() or "codex")
            results[ch] = {"ok": problem is None, "status": "codex-cli",
                           "latency_ms": round((time.monotonic() - t0) * 1000),
                           "model": _codex_label(raw.get(f"{ch}_MODEL", "")), "base_url": "codex-cli",
                           "error": problem or ""}
            continue
        if f"{ch}_API_KEY" not in raw:
            results[ch] = {"ok": False, "status": "unconfigured", "latency_ms": None, "model": "", "error": "No key"}
            continue
        url = raw.get(f"{ch}_BASE_URL", "").rstrip("/") + "/chat/completions"
        model = raw.get(f"{ch}_MODEL", "step-5")
        is_kimi = "kimi" in model.lower() or "k3" in model.lower()
        probe_payload: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": "ok"}], "max_tokens": 4}
        if is_kimi:
            probe_payload["temperature"] = 1.0
        body = json.dumps(probe_payload).encode()
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {raw[f'{ch}_API_KEY']}",
                "Content-Type": "application/json",
                "User-Agent": "claude-code/1.0",
            },
        )
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                dt = round((time.monotonic() - t0) * 1000)
                results[ch] = {"ok": True, "status": r.status, "latency_ms": dt, "model": model, "base_url": raw.get(f"{ch}_BASE_URL", ""), "error": ""}
        except urllib.error.HTTPError as e:
            dt = round((time.monotonic() - t0) * 1000)
            err = e.read().decode("utf-8", errors="replace")[:160]
            results[ch] = {"ok": False, "status": e.code, "latency_ms": dt, "model": model, "base_url": raw.get(f"{ch}_BASE_URL", ""), "error": err}
        except Exception as e:
            dt = round((time.monotonic() - t0) * 1000)
            results[ch] = {"ok": False, "status": -1, "latency_ms": dt, "model": model, "base_url": raw.get(f"{ch}_BASE_URL", ""), "error": str(e)[:160]}
    return {"timestamp": time.time(), "channels": results}


@app.get("/api/channels/telemetry")
def api_channel_telemetry() -> dict[str, Any]:
    """Return live per-key concurrency and failover telemetry when available."""
    return {"timestamp": time.time(), "telemetry": load_live_channel_telemetry()}


@app.get("/api/models/{model}/details")
def api_model_details(model: str) -> dict[str, Any]:
    """Per-task breakdown (S1 shots/errors, S2 tier health, PASS/FAIL/UNK) for a live model."""
    safe_m = Path(model).name
    s1_dir = OUT_12M / safe_m / "stage1_route_a_v5" / safe_m
    s2_dir = OUT_12M / safe_m / "stage2_hybrid_v2" / safe_m
    if not s1_dir.is_dir() and not s2_dir.is_dir():
        raise HTTPException(status_code=404, detail="Live model directory not found")
    manifest = get_manifest()
    by_tid: dict[str, list[dict[str, Any]]] = {}
    for r in manifest:
        by_tid.setdefault(r["task_id"], []).append(r)

    tasks_out: list[dict[str, Any]] = []
    for tid in sorted(by_tid):
        t_s1 = s1_dir / tid
        t_s2 = s2_dir / tid
        if not t_s1.is_dir() and not t_s2.is_dir():
            continue
        scens = list(t_s1.glob("scenarios/*/evidence_pack.json")) if t_s1.is_dir() else []
        zero_shots = 0
        err_scens = 0
        for ep in scens:
            try:
                pk = json.loads(ep.read_text(encoding="utf-8"))
                if len(pk.get("shots") or []) == 0:
                    zero_shots += 1
                if pk.get("errors"):
                    err_scens += 1
            except Exception:
                err_scens += 1
        s1_map = {}
        if t_s1.is_dir():
            for rp in t_s1.glob("atoms/*/result.json"):
                try:
                    d = json.loads(rp.read_text(encoding="utf-8"))
                    s1_map[d.get("atom_id") or rp.parent.name] = d
                except Exception:
                    pass
        s2_map = {}
        s2_exact = 0
        if t_s2.is_dir():
            for rp in t_s2.glob("*/result.json"):
                try:
                    d = json.loads(rp.read_text(encoding="utf-8"))
                    s2_map[d.get("atom_id") or rp.parent.name] = d
                    if (d.get("provenance") or {}).get("scenario_match_tier") == "exact_or_parent":
                        s2_exact += 1
                except Exception:
                    pass
        p_cnt = f_cnt = u_cnt = 0
        unk_r: Counter[str] = Counter()
        for r in by_tid[tid]:
            aid = r["atom_id"]
            v1 = (s1_map.get(aid) or {}).get("status")
            v2 = (s2_map.get(aid) or {}).get("status")
            if v1 in {"PASS", "FAIL"}:
                st = v1
            elif v2 in {"PASS", "FAIL"}:
                st = v2
            else:
                st = "UNKNOWN"
                unk_r[str((s2_map.get(aid) or {}).get("reason") or "pending_s2")] += 1
            if st == "PASS": p_cnt += 1
            elif st == "FAIL": f_cnt += 1
            else: u_cnt += 1
        tasks_out.append({
            "task_id": tid,
            "atoms": len(by_tid[tid]),
            "pass": p_cnt,
            "fail": f_cnt,
            "unknown": u_cnt,
            "scenarios": len(scens),
            "zero_shots": zero_shots,
            "err_scens": err_scens,
            "s2_total": len(s2_map),
            "s2_exact": s2_exact,
            "top_unk_reason": unk_r.most_common(1)[0][0] if unk_r else "",
        })
    tasks_out.sort(key=lambda x: (-x["unknown"], -x["err_scens"], x["task_id"]))
    return {"model": safe_m, "tasks": tasks_out}


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_path = SCRIPT_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


def main() -> int:
    port = int(os.environ.get("EVAL_MONITOR_PORT", "8765"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
