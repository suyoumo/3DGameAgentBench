#!/usr/bin/env python3
"""Evaluate one model's 65 HardBench tasks with the Codex subscription judge (Stage 1 + Stage 2, lean v3.1).

Step-by-step guide: docs/CODEX_EVAL_GUIDE.md. Every task runs the unchanged
scripts/hardbench_release/eval_monitor/run_managed_eval_v31.py in its own output directory; this file only
checks the inputs, schedules the tasks, and summarizes the results.

Subcommands (all take --model and --out; see --help of each):
  prepare  copy a flat package ("one folder per task, each with index.html") into the layout the evaluator reads
  check    verify code version, Codex login, browser, manifest and game files -- no model call, zero quota
  run      evaluate every task not finished yet (resumable; an <out>/PAUSE file or the credit guard stops new tasks)
  status   what is done, failed, still to do
  summary  per-atom verdicts, PASS/FAIL/UNKNOWN counts and the official IRT-DW2 score
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
RUNNER = REPO / "scripts/hardbench_release/eval_monitor/run_managed_eval_v31.py"
PYTHONPATH = ".:runtime_module:authoring_module:scripts/hardbench_release"
HISTORICAL_EVALUATOR = "3280854f"
EXPECTED_EVALUATOR = "12d9c44e9dc0c895866bfce634bdafd1333c4f279c0680c9a03f6be282dab9d1"
DEFAULT_JUDGE = "gpt-6.1-terra"
# hardbench_frozen_AG_V3_H4_IRT_DW2.json: the frozen 580-atom / 65-task set every score so far was computed on.
EXPECTED_MANIFEST_SHA256 = "191a600aad7538b8cda25d0e6eaa4694f4ab4541dde5dc1cd8256224f470e0c7"
# Python environment of every earlier Codex result (see requirements-locked.txt next to this file). Fixed: it decides
# what evidence the judge sees (e.g. Pillow would add screenshot pixel diffs to the Stage 1 prompt).
LOCKED_REQUIREMENTS = Path(__file__).with_name("requirements-locked.txt")
EXPECTED_PYTHON = "3.12.16"
LOCAL_PACKAGES = {"threejs-arena", "arena-runtime", "arena-authoring"}  # this repo, installed as editables
EXPECTED_CHROMIUM = "159.0.8154.6"  # what playwright 1.65.2 installs
# Per task: one channel, 4 parallel Codex calls, one browser scenario at a time (the validated setting).
CONCURRENCY = {
    "channels": {
        "CH1": {"enabled": True, "api_conc": 4, "rpm": 0.0, "s1_task_conc": 1, "s1_scen_conc": 1, "s2_batch_conc": 2},
        "CH2": {"enabled": False}, "CH3": {"enabled": False}, "CH4": {"enabled": False},
    },
    "batch_size": 4,
    "max_source_chars": 520000,
}
GUARD_SECONDS = 180

for p in (REPO, REPO / "runtime_module", REPO / "authoring_module", REPO / "scripts/hardbench_release"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def say(msg: str) -> None:
    print(f"{now()} {msg}", flush=True)


def load_manifest(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def manifest_tasks(rows: list[dict]) -> list[str]:
    """Task ids, the task with the most atoms first (long tasks start early, so the run ends sooner)."""
    count: dict[str, int] = {}
    for r in rows:
        count[r["task_id"]] = count.get(r["task_id"], 0) + 1
    return sorted(count, key=lambda t: (-count[t], t))


def selected_tasks(args, rows: list[dict]) -> list[str]:
    tasks = manifest_tasks(rows)
    if getattr(args, "tasks", "all") == "all":
        return tasks
    wanted = {t.strip() for t in args.tasks.split(",") if t.strip()}
    return [t for t in tasks if t in wanted]


def final_rounds(rows: list[dict]) -> dict[str, int]:
    return {r["task_id"]: int(r["final_round"]) for r in rows if r.get("final_round")}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def model_dir(args) -> Path:
    return Path(args.out).resolve() / args.model


# --- prepare ---------------------------------------------------------------------------------------------------

def task_id_of(name: str) -> str | None:
    """T003, T3_..., T100_825_..., U007, u_7_... -> T003 / T100 / U007."""
    m = re.fullmatch(r"([TtUu])_?0*(\d+)(?:_.*)?", name)
    return f"{m.group(1).upper()}{int(m.group(2)):03d}" if m else None


def cmd_prepare(args) -> int:
    src, root = Path(args.src).resolve(), Path(args.runs_root).resolve()
    rounds = final_rounds(load_manifest(Path(args.manifest)))
    copied, skipped = 0, []
    for d in sorted(p for p in src.iterdir() if p.is_dir()):
        task = task_id_of(d.name)
        if task is None or task not in rounds or not (d / "index.html").is_file():
            skipped.append(d.name)
            continue
        dest = root / args.model / task / "builds" / f"001-{args.model}" / "checkpoints" / f"cp{rounds[task]}" / "game"
        if dest.exists():
            print(f"refusing: {dest} already exists (delete it first if you really want to replace it)")
            return 2
        shutil.copytree(d, dest)
        copied += 1
    print(f"copied {copied} tasks into {root / args.model}")
    if skipped:
        print(f"not copied ({len(skipped)}; not a manifest task, or no index.html directly inside): {skipped}")
    missing = sorted(set(rounds) - {task_id_of(p.name) for p in src.iterdir() if p.is_dir()})
    if missing:
        print(f"manifest tasks with no folder in --src ({len(missing)}): {missing}")
    return 0


# --- check -----------------------------------------------------------------------------------------------------

def evaluator_sha() -> str:
    code = "from app.services.trajectory_evaluator import LOADED_EVALUATOR_SHA256 as s; print(s)"
    env = dict(os.environ, PYTHONPATH=PYTHONPATH)
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)
    return out.stdout.strip() or f"error: {out.stderr.strip()[-300:]}"


def find_codex(args) -> str | None:
    return shutil.which(args.codex_bin) if args.codex_bin else shutil.which("codex")


def codex_quota(codex: str, timeout: float = 30) -> dict | None:
    """Rate-limit windows and credits via `codex app-server` (account/rateLimits/read). No model call."""
    try:
        proc = subprocess.Popen([codex, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, bufsize=1)
    except OSError:
        return None
    replies: dict = {}

    def reader():
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "id" in msg:
                replies[msg["id"]] = msg

    threading.Thread(target=reader, daemon=True).start()

    def ask(rid, method, params=None):
        msg = {"method": method, "id": rid}
        if params is not None:
            msg["params"] = params
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
        end = time.time() + timeout
        while time.time() < end and rid not in replies:
            time.sleep(0.1)
        return replies.get(rid)

    try:
        if not ask(0, "initialize", {"clientInfo": {"name": "run_codex_eval", "version": "1"}}):
            return None
        proc.stdin.write(json.dumps({"method": "initialized"}) + "\n")
        proc.stdin.flush()
        rep = ask(1, "account/rateLimits/read")
    except (OSError, ValueError):
        return None
    finally:
        proc.terminate()
    if not rep or "result" not in rep:
        return None
    snap = rep["result"].get("rateLimits") or {}
    week = snap.get("secondary") or snap.get("primary") or {}
    for key in ("primary", "secondary"):  # the 7-day window
        w = snap.get(key) or {}
        if (w.get("windowDurationMins") or 0) >= 7 * 1440:
            week = w
    credits = snap.get("credits") or {}
    balance = credits.get("balance")
    return {
        "used_percent": week.get("usedPercent"),
        "resets": dt.datetime.fromtimestamp(week["resetsAt"]).strftime("%m-%d %H:%M") if week.get("resetsAt") else None,
        "reached": snap.get("rateLimitReachedType"),
        "credits": float(balance) if balance not in (None, "") else None,
    }


def browser_version() -> tuple[str | None, str]:
    """(Chromium version, "") if headless Chromium starts, else (None, last error line)."""
    code = ("from playwright.sync_api import sync_playwright\n"
            "with sync_playwright() as p:\n    b = p.chromium.launch(); print(b.version); b.close()")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    if out.returncode == 0 and out.stdout.strip():
        return out.stdout.strip().splitlines()[-1], ""
    return None, (out.stderr.strip().splitlines() or ["unknown error"])[-1]


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked_requirements(path: Path = LOCKED_REQUIREMENTS) -> dict[str, str]:
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, _, version = line.partition("==")
            pins[_norm(name)] = version.strip()
    return pins


def installed_packages() -> dict[str, str]:
    import importlib.metadata as md
    return {_norm(d.metadata["Name"]): d.version for d in md.distributions() if d.metadata["Name"]}


def env_differences(installed: dict[str, str], locked: dict[str, str]) -> list[str]:
    """Every way the Python packages differ from the locked list (this repo's own editable packages excluded)."""
    have = {n: v for n, v in installed.items() if n not in LOCAL_PACKAGES}
    out = [f"{n} {have[n]} (locked {locked[n]})" for n in sorted(locked) if n in have and have[n] != locked[n]]
    out += [f"{n} missing (locked {locked[n]})" for n in sorted(locked) if n not in have]
    out += [f"{n} {have[n]} is installed but not in the locked list" for n in sorted(have) if n not in locked]
    return out


def discover(runs_root: Path, model: str) -> dict[str, str]:
    from app.services.lean_assertion.run_discovery import discover_model_entries
    return discover_model_entries(runs_root, model_name=model)


def cmd_check(args) -> int:
    fails, warns = [], []

    def ok(msg):
        print(f"  OK    {msg}")

    def fail(msg):
        fails.append(msg)
        print(f"  FAIL  {msg}")

    def warn(msg):
        warns.append(msg)
        print(f"  WARN  {msg}")

    print(f"Checking model {args.model} (no model calls, zero quota)")
    sha = evaluator_sha()
    if sha.startswith(EXPECTED_EVALUATOR):
        ok(f"audited evaluator {sha[:12]}, a separate protocol from historical {HISTORICAL_EVALUATOR}")
    elif args.allow_other_evaluator and not sha.startswith("error"):
        warn(f"evaluator code {sha[:12]} != {EXPECTED_EVALUATOR}: results are NOT comparable with earlier ones")
    else:
        fail(f"evaluator code {sha[:60]} != {EXPECTED_EVALUATOR}: wrong branch or edited files "
             "(guide step 1; `git status` must show no modified files)")

    codex = find_codex(args)
    if not codex:
        fail("codex CLI not found (guide step 2: install it, or pass --codex-bin)")
    else:
        ver = subprocess.run([codex, "--version"], capture_output=True, text=True).stdout.strip()
        login = subprocess.run([codex, "login", "status"], capture_output=True, text=True)
        text = (login.stdout + login.stderr).strip()
        if login.returncode != 0 or "not logged in" in text.lower():
            fail(f"codex is not logged in ({text[:120]}); run `codex login` (guide step 2)")
        elif "api key" in text.lower():
            fail(f"codex is logged in with an API key ({text[:80]}): this evaluation must use the ChatGPT "
                 "subscription -- run `codex logout`, then `codex login` and choose ChatGPT (guide step 2)")
        else:
            ok(f"codex {ver} at {codex}: {text.splitlines()[0] if text else 'logged in'}")
        q = codex_quota(codex)
        if q:
            msg = (f"Codex quota: weekly used {q['used_percent']}%, resets {q['resets']}, "
                   f"limit reached={q['reached']}, paid credits balance={q['credits']}")
            (warn if q["reached"] or (q["used_percent"] or 0) >= 85 else ok)(msg)
        else:
            warn("could not read the Codex quota (the run still works; the credit guard will be off)")

    py = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info[:2] != (3, 12):
        fail(f"Python {py} ({sys.executable}); the evaluation needs Python 3.12 (guide step 1)")
    elif py != EXPECTED_PYTHON:
        warn(f"Python {py}; earlier results used {EXPECTED_PYTHON} (guide step 1)")
    else:
        ok(f"Python {py} ({sys.executable})")
    diffs = env_differences(installed_packages(), locked_requirements())
    if diffs:
        fail(f"Python packages differ from {LOCKED_REQUIREMENTS.name} ({len(diffs)}): {'; '.join(diffs[:8])}"
             + (" ..." if len(diffs) > 8 else "") + " -- recreate the environment exactly as in guide step 1")
    else:
        ok(f"Python packages identical to {LOCKED_REQUIREMENTS.name} (playwright {installed_packages().get('playwright')}, no Pillow)")

    chromium, error = browser_version()
    if chromium is None:
        fail(f"Chromium does not start: {error} (guide step 1: install the browser with the venv's playwright)")
    elif chromium != EXPECTED_CHROMIUM:
        warn(f"headless Chromium {chromium} starts, but earlier results used {EXPECTED_CHROMIUM} (guide step 1)")
    else:
        ok(f"headless Chromium {chromium} starts")

    manifest = Path(args.manifest)
    if not manifest.is_file():
        fail(f"manifest not found: {manifest}")
        return _verdict(fails, warns)
    rows = load_manifest(manifest)
    digest = sha256(manifest)
    if digest == EXPECTED_MANIFEST_SHA256:
        ok(f"manifest {manifest.name}: {len(rows)} atoms / {len(manifest_tasks(rows))} tasks, sha256 {digest[:12]}")
    else:
        fail(f"manifest {manifest} has sha256 {digest[:12]}, expected {EXPECTED_MANIFEST_SHA256[:12]}: "
             "wrong file or wrong version (guide step 3)")
    tasks = selected_tasks(args, rows)
    if not tasks:
        fail(f"--tasks {args.tasks} matches no manifest task")
        return _verdict(fails, warns)

    lock = {}
    if args.entries_lock:
        registered = json.loads(Path(args.entries_lock).read_text(encoding="utf-8"))["models"]
        lock = (registered.get(args.model) or {}).get("entries", {})
        if not lock:
            fail(f"model name {args.model!r} is not in {Path(args.entries_lock).name} -- check the spelling "
                 f"(registered: {', '.join(sorted(registered))}); for an unregistered model leave out --entries-lock")
    runs_root = Path(args.runs_root).resolve()
    entries = discover(runs_root, args.model) if runs_root.is_dir() else {}
    if not entries:
        fail(f"no games found for {args.model} under {runs_root} "
             f"(expected {runs_root}/{args.model}/T003/.../index.html; guide step 3)")
        return _verdict(fails, warns)
    from app.services.lean_assertion.run_discovery import entry_rounds, verified_single_checkpoint

    rounds = final_rounds(rows)
    missing = [t for t in tasks if t not in entries]
    if missing:
        fail(f"{len(missing)} tasks have no game: {missing}")
    mismatch, early = [], []
    for t in tasks:
        if t not in entries:
            continue
        path = entries[t]
        if lock.get(t) and sha256(Path(path)) != lock[t]["source_sha256"]:
            mismatch.append(t)
        cps = entry_rounds(Path(path).relative_to(runs_root))
        if lock and not lock.get(t):
            fail(f"{t} has no entry in the specified lock")
        if (rounds.get(t) and cps and cps[-1] < rounds[t]
                and not (cps == (1,) and verified_single_checkpoint(
                    Path(path), (lock.get(t) or {}).get("source_sha256", "")))):
            early.append(f"{t}(cp{cps[-1]}<final {rounds[t]})")
    if lock and not mismatch and not missing and all(lock.get(t) for t in tasks):
        ok(f"all {len(tasks)} game files are byte-identical to the entries lock")
    if mismatch:
        fail(f"{len(mismatch)} game files differ from the entries lock (wrong round or wrong package): {mismatch}")
    if early:
        fail(f"{len(early)} games look like an earlier round, not the final one: {early}")
    if not missing:
        ok(f"{len(tasks)}/{len(tasks)} tasks have a game file (e.g. {tasks[0]}: {entries[tasks[0]]})")

    out = Path(args.out).resolve()
    if out == runs_root or runs_root in out.parents:
        fail(f"--out {out} is inside --runs-root; put it somewhere else")
    else:
        out.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(out).free / 1e9
        (ok if free >= 10 else warn)(f"output {out} ({free:.0f} GB free; one model needs about 3 GB)")
    return _verdict(fails, warns)


def _verdict(fails, warns) -> int:
    if fails:
        print(f"CHECK FAILED: fix the {len(fails)} FAIL item(s) above, then run check again.")
        return 1
    print("CHECK PASSED" + (f" with {len(warns)} warning(s) -- read them before running." if warns else "."))
    return 0


# --- run -------------------------------------------------------------------------------------------------------

def job_state(job: Path) -> str:
    if (job / "DONE.json").is_file():
        return "done"
    if (job / "FAILED.json").is_file():
        return "failed"
    return "partial" if job.exists() else "todo"


def run_one(args, task: str, env_file: Path) -> dict:
    mdir = model_dir(args)
    job = mdir / "jobs" / task
    if job.exists():  # an interrupted or failed attempt: keep it aside, start clean
        old = mdir / "_old_attempts" / f"{task}.{dt.datetime.now():%Y%m%d-%H%M%S}"
        old.parent.mkdir(parents=True, exist_ok=True)
        job.rename(old)
    (job / "eval_monitor").mkdir(parents=True)
    (job / "eval_monitor" / "concurrency_config.json").write_text(json.dumps(CONCURRENCY, indent=1))
    env = dict(os.environ)
    env.pop("OPENAI_API_KEY", None)  # the judge must use the Codex subscription, never an API key
    env.update({
        "HARDBENCH_OUT_12M": str(job), "HARDBENCH_ENV_FILE": str(env_file),
        "HARDBENCH_V31_MANIFEST": str(Path(args.manifest).resolve()),
        "HARDBENCH_RUNS_17M": str(Path(args.runs_root).resolve()), "PYTHONPATH": PYTHONPATH,
    })
    cmd = [sys.executable, "-u", str(RUNNER), "--model", args.model, "--package-dir", "__AUTO__", "--mode", "full",
           "--tasks", task, "--no-auto-heal", "--job-id", f"{args.model}_{task}"]
    start = time.time()
    with (job / "run.log").open("w", encoding="utf-8") as log:
        rc = subprocess.run(cmd, cwd=REPO, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT).returncode
    wall = round(time.time() - start, 1)
    finished = "MANAGED EVAL DONE" in (job / "run.log").read_text(encoding="utf-8", errors="replace")
    record = {"task": task, "model": args.model, "returncode": rc, "wall_seconds": wall, "finished_at": now(),
              **codex_calls(job)}
    if rc == 0 and finished:
        record["verdicts"] = count(job_verdicts(job, args.model, task, rows_for(args, task)))
        (job / "DONE.json").write_text(json.dumps(record, indent=1))
    elif STOPPING.is_set():
        record["interrupted"] = True  # stopped by the user: leave it "interrupted", the next run redoes it
    else:
        (job / "FAILED.json").write_text(json.dumps(record, indent=1))
    return record


def codex_calls(job: Path) -> dict:
    """Judge calls of one task. A failed call is retried with the same prompt, so a failure only matters when
    no attempt with that prompt ever completed ("unanswered"; the atoms behind it may have become UNKNOWN)."""
    answered: dict[str, bool] = {}
    calls = errors = 0
    for f in (job / "_codex_calls").rglob("result.json"):
        calls += 1
        try:
            done = json.loads(f.read_text(encoding="utf-8")).get("status") == "completed"
        except ValueError:
            done = False
        try:
            key = json.loads((f.parent / "request.json").read_text(encoding="utf-8")).get("prompt_sha256") or str(f.parent)
        except (OSError, ValueError):
            key = str(f.parent)
        errors += not done
        answered[key] = answered.get(key, False) or done
    return {"codex_calls": calls, "codex_call_errors": errors,
            "codex_prompts_unanswered": sum(not ok for ok in answered.values())}


STOPPING = threading.Event()


def descendants(root: int) -> list[int]:
    """All processes below `root` (children, grandchildren, ...), including ones that started their own session."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, stack = [], [root]
    while stack:
        for child in children.get(stack.pop(), []):
            found.append(child)
            stack.append(child)
    return found


def stop_tree(root: int, grace: float = 10.0) -> int:
    """SIGTERM every process below `root` (evaluator, codex, browsers), SIGKILL whatever is left after `grace` s."""
    pids = descendants(root)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    deadline = time.time() + grace
    alive = list(pids)
    while alive and time.time() < deadline:
        time.sleep(0.5)
        alive = [p for p in alive if _alive(p)]
    for pid in alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    return len(pids)


def _alive(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


_rows_cache: dict = {}


def rows_for(args, task: str) -> list[dict]:
    key = str(Path(args.manifest).resolve())
    if key not in _rows_cache:
        _rows_cache[key] = load_manifest(Path(key))
    return [r for r in _rows_cache[key] if r["task_id"] == task]


def results(root: Path, task: str, model: str) -> dict[str, str]:
    from app.services.lean_assertion.run_discovery import is_valid_route_a_verdict
    found = {}
    if root.is_dir():
        for f in root.rglob("result.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if d.get("atom_id") and d.get("task_id") == task and d.get("model") == model:
                if d["atom_id"] in found:
                    raise ValueError(f"Duplicate judgment at {f}")
                found[d["atom_id"]] = is_valid_route_a_verdict(d)
    return found


def job_verdicts(job: Path, model: str, task: str, rows: list[dict]) -> dict[str, str]:
    """Stage 1 verdict if decided, else Stage 2 verdict if decided, else UNKNOWN (the pipeline's own rule)."""
    s1 = results(job / model / "stage1_route_a_v5" / model / task / "atoms", task, model)
    s2 = results(job / model / "stage2_hybrid_v2" / model / task, task, model)
    out = {}
    for r in rows:
        a, b = s1.get(r["atom_id"]), s2.get(r["atom_id"])
        out[r["atom_id"]] = a if a in ("PASS", "FAIL") else (b if b in ("PASS", "FAIL") else "UNKNOWN")
    return out


def count(verdicts: dict[str, str]) -> dict[str, int]:
    return {k: sum(v == k for v in verdicts.values()) for k in ("PASS", "FAIL", "UNKNOWN")}


def credit_guard(codex: str, pause: Path, stop: threading.Event, log) -> None:
    """Create the PAUSE file once paid credits start being spent or a usage limit is reached."""
    start = codex_quota(codex)
    if not start:
        log("credit guard OFF: could not read the Codex quota")
        return
    log(f"credit guard on: weekly used {start['used_percent']}%, credits {start['credits']}")
    while not stop.wait(GUARD_SECONDS):
        q = codex_quota(codex)
        if not q:
            continue
        spent = start["credits"] is not None and q["credits"] is not None and q["credits"] < start["credits"]
        if (spent or q["reached"]) and not pause.exists():
            reason = "paid credits are being spent" if spent else f"usage limit reached ({q['reached']})"
            pause.write_text(f"{now()} credit guard: {reason}; weekly used {q['used_percent']}%\n")
            log(f"PAUSED by the credit guard: {reason}. Running tasks finish; no new task starts.")


def cmd_run(args) -> int:
    if cmd_check(args) != 0:
        return 1
    pause = Path(args.out).resolve() / "PAUSE"
    if pause.exists():
        print(f"PAUSE file present ({pause}): {pause.read_text().strip()}\n"
              f"Nothing started. Delete that file (rm {pause}) when you want to continue, then run again.")
        return 1
    mdir = model_dir(args)
    from app.services.lean_assertion.run_discovery import verify_reused_source
    entries = discover(Path(args.runs_root).resolve(), args.model)
    for tid in selected_tasks(args, load_manifest(Path(args.manifest))):
        job = mdir / "jobs" / tid
        if job_state(job) == "done":
            verify_reused_source(job, args.model, tid, Path(entries[tid]),
                                 judge_models={args.judge}, judge_effort="xhigh")
    mdir.mkdir(parents=True, exist_ok=True)
    pidfile = mdir / "runner.pid"
    if pidfile.exists():
        try:
            os.kill(int(pidfile.read_text().split()[0]), 0)
            print(f"another run of {args.model} is active (pid in {pidfile}); stop it first or wait")
            return 1
        except (ProcessLookupError, PermissionError, ValueError):  # stale file (that process is gone)
            pass
    pidfile.write_text(f"{os.getpid()}\n")
    env_file = mdir / "codex_channels.env"
    env_file.write_text("# Codex subscription judge (no API key)\nCH1_TRANSPORT=codex-cli\n"
                        f"CH1_MODEL={args.judge}\nCH1_CODEX_BIN={find_codex(args)}\n")
    tasks = selected_tasks(args, load_manifest(Path(args.manifest)))
    todo = [t for t in tasks if job_state(mdir / "jobs" / t) != "done"]
    total, done_before = len(tasks), len(tasks) - len(todo)
    say(f"{args.model}: {total} tasks, {done_before} already done, {len(todo)} to run with {args.workers} workers")
    lock = threading.Lock()
    finished = [done_before]
    stop = threading.Event()
    guard = None
    if not args.no_credit_guard:
        guard = threading.Thread(target=credit_guard, args=(find_codex(args), pause, stop, say), daemon=True)
        guard.start()

    def on_stop(signum, _frame) -> None:
        if STOPPING.is_set():
            return
        STOPPING.set()
        say(f"stop requested ({signal.Signals(signum).name}): stopping every evaluator / codex / browser process ...")
        n = stop_tree(os.getpid())
        say(f"stopped {n} processes. Unfinished tasks stay 'interrupted'; run the same command again to resume.")

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)

    def worker(task: str) -> None:
        if pause.exists() or STOPPING.is_set():
            return
        say(f"START {task}")
        rec = run_one(args, task, env_file)
        with lock:
            if "verdicts" in rec:
                finished[0] += 1
                v = rec["verdicts"]
                say(f"[{finished[0]}/{total}] DONE {task} in {rec['wall_seconds'] / 60:.1f} min  "
                    f"PASS {v['PASS']} / FAIL {v['FAIL']} / UNKNOWN {v['UNKNOWN']}"
                    + (f"  WARNING: {rec['codex_prompts_unanswered']} judge prompt(s) never got an answer, "
                       "even after retries" if rec.get("codex_prompts_unanswered") else ""))
            elif rec.get("interrupted"):
                say(f"INTERRUPTED {task} (will be redone by the next run)")
            else:
                say(f"FAILED {task} (exit {rec['returncode']}); see {mdir / 'jobs' / task / 'run.log'}")

    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            list(pool.map(worker, todo))
    finally:
        stop.set()
        pidfile.unlink(missing_ok=True)
    states = {t: job_state(mdir / "jobs" / t) for t in tasks}
    failed = [t for t, s in states.items() if s == "failed"]
    left = [t for t, s in states.items() if s in ("todo", "partial")]
    say(f"{args.model}: {sum(s == 'done' for s in states.values())}/{total} done, failed {failed}, not run {left}")
    if pause.exists():
        say(f"PAUSE file present ({pause}): {pause.read_text().strip()}")
    if failed or left:
        say("Run the same command again to retry the failed / remaining tasks (finished tasks are skipped).")
        return 1
    return cmd_summary(args)


# --- status / summary ------------------------------------------------------------------------------------------

def cmd_status(args) -> int:
    mdir = model_dir(args)
    tasks = selected_tasks(args, load_manifest(Path(args.manifest)))
    states = {t: job_state(mdir / "jobs" / t) for t in tasks}
    pid = (mdir / "runner.pid").read_text().strip() if (mdir / "runner.pid").exists() else None
    print(f"{args.model}: done {sum(s == 'done' for s in states.values())}/{len(tasks)}  "
          f"failed {[t for t, s in states.items() if s == 'failed']}  "
          f"running or interrupted {[t for t, s in states.items() if s == 'partial']}  "
          f"runner pid {pid or '-'}")
    pause = Path(args.out).resolve() / "PAUSE"
    if pause.exists():
        print(f"PAUSE: {pause.read_text().strip()}")
    return 0


def cmd_summary(args) -> int:
    from score_model_irt_dw2 import score_from_frozen
    rows = load_manifest(Path(args.manifest))
    mdir = model_dir(args)
    # task -> atom_id -> verdict. Keyed by task: some atom_ids (e.g. H01.A1) occur in several tasks.
    verdicts: dict[str, dict[str, str]] = {}
    per_task, missing, calls, call_errors = {}, [], 0, {}
    for task in manifest_tasks(rows):
        job = mdir / "jobs" / task
        task_rows = [r for r in rows if r["task_id"] == task]
        if job_state(job) != "done":
            missing.append(task)
            verdicts[task] = {r["atom_id"]: "SKIP_MISSING_TASK" for r in task_rows}
            continue
        v = job_verdicts(job, args.model, task, task_rows)
        verdicts[task] = v
        per_task[task] = count(v)
        job_calls = codex_calls(job)
        calls += job_calls["codex_calls"]
        if job_calls["codex_prompts_unanswered"]:
            call_errors[task] = job_calls["codex_prompts_unanswered"]
    ordered = [verdicts[r["task_id"]][r["atom_id"]] for r in rows]
    score = score_from_frozen(rows, ordered, reg=float(rows[0].get("irt_calibration_reg", 0.5)))
    c = count({(t, a): v for t, tv in verdicts.items() for a, v in tv.items() if v != "SKIP_MISSING_TASK"})
    n = sum(c.values())
    summary = {"model": args.model, "judge": f"codex-cli/{args.judge}", "evaluator_expected": EXPECTED_EVALUATOR,
               "tasks_done": len(per_task), "tasks_missing": missing, "atoms": n, **c,
               "decided_pct": round(score["decided_pct"], 2), "irt_dw2_pct": round(score["irt_dw2_pct"], 2),
               "raw_dw2_pct": round(score["raw_dw2_pct"], 2), "theta": round(score["theta"], 4),
               "codex_calls": calls, "tasks_with_unanswered_codex_prompts": call_errors,
               "manifest": Path(args.manifest).name, "per_task": per_task, "created_at": now()}
    (mdir / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    (mdir / "verdicts.json").write_text(json.dumps(verdicts, indent=1, ensure_ascii=False))
    lines = [f"# {args.model} -- Codex judge ({args.judge}) summary", "",
             f"- tasks done: {len(per_task)}/{len(per_task) + len(missing)}" + (f" (missing: {', '.join(missing)})" if missing else ""),
             f"- atoms: {n}; PASS {c['PASS']} / FAIL {c['FAIL']} / UNKNOWN {c['UNKNOWN']}; decided {score['decided_pct']:.1f}%",
             f"- **IRT-DW2 (official main score): {score['irt_dw2_pct']:.1f}%**; Raw-DW2 {score['raw_dw2_pct']:.1f}%; theta {score['theta']:+.3f}",
             f"- Codex calls: {calls}; tasks with judge prompts that never got an answer: {call_errors or 'none'}",
             "", "| task | PASS | FAIL | UNKNOWN |", "|---|---:|---:|---:|"]
    lines += [f"| {t} | {v['PASS']} | {v['FAIL']} | {v['UNKNOWN']} |" for t, v in sorted(per_task.items())]
    (mdir / "SUMMARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:6]))
    print(f"written: {mdir / 'SUMMARY.md'}, summary.json, verdicts.json")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    # Every subcommand accepts the same options, so one saved option list works for all of them
    # (options a subcommand does not need are ignored).
    commands = (
        ("prepare", cmd_prepare, "copy a flat package into the evaluator layout", ("runs_root", "src")),
        ("check", cmd_check, "verify everything before a run (zero quota)", ("runs_root", "out")),
        ("run", cmd_run, "evaluate all unfinished tasks (resumable)", ("runs_root", "out")),
        ("status", cmd_status, "what is done / failed / interrupted", ("out",)),
        ("summary", cmd_summary, "verdict counts and the IRT-DW2 score", ("out",)),
    )
    for name, func, text, needs in commands:
        p = sub.add_parser(name, help=text, description=text)
        p.add_argument("--model", required=True, help="model folder name, e.g. gpt62sol")
        p.add_argument("--manifest", required=True, help="hardbench_frozen_AG_V3_H4_IRT_DW2.json")
        p.add_argument("--runs-root", required="runs_root" in needs,
                       help="folder that contains <model>/<task>/.../index.html")
        p.add_argument("--out", required="out" in needs, help="output folder (outside --runs-root)")
        p.add_argument("--src", required="src" in needs,
                       help="prepare only: folder with one sub-folder per task, each containing index.html")
        p.add_argument("--entries-lock", help="entries_lock.json: verify every game file is the registered one")
        p.add_argument("--codex-bin", help="codex executable (default: `codex` on PATH)")
        p.add_argument("--judge", default=DEFAULT_JUDGE)
        p.add_argument("--tasks", default="all", help="all, or comma-separated ids like T003,T009")
        p.add_argument("--workers", type=int, default=8, help="run: tasks evaluated at the same time (default 8)")
        p.add_argument("--no-credit-guard", action="store_true", help="run: do not pause when paid credits get spent")
        p.add_argument("--allow-other-evaluator", action="store_true", help=argparse.SUPPRESS)
        p.set_defaults(func=func)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
