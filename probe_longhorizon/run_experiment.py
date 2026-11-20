"""Deprecated whole-run judge experiment runner.

Reads milestones from suite.json's embedded annotations. Runs:
  generate → smoke → judge → commit per checkpoint.

Usage:
  python run_experiment.py --allow-legacy-judge --suite grappling_platformer --harness qoderclicn+default
"""
import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings
from app.services.executor import execute_harness, continue_harness
from app.services.suite_runner import get_suite, build_prompt_with_assets
from app.services.scoring import JudgeUnmeasurable, detect_infra_failure
from probe_longhorizon.smoke import smoke_check, label_chain

os.environ.setdefault("QODER_MODEL_STREAM_IDLE_TIMEOUT_MS", "600000")

SECTION_RE = re.compile(r'^#{2,4}\s*(\d+)\.', re.MULTILINE)
STATE_ASSIGN_RE = re.compile(r'window\.__arena_state\s*=\s*\{')

MILESTONE_PROMPT = """You are continuing work on an EXISTING project in {sandbox_path}/.

The project already contains working code from earlier milestones. Before writing anything:
1. List the files in {sandbox_path}/ and READ {sandbox_path}/index.html to see what is already built.

Then implement the next milestone below, ADDING to what is already there.

HARD RULES:
- Do NOT rewrite index.html from scratch. Make incremental edits to the existing file.
- Do NOT remove, disable, or break any feature that already works.
- Keep the same technical stack, the same import map, and the same window.__arena_state object —
  ADD new fields to it, do not replace it.
- The main file must remain {sandbox_path}/index.html

{feedback}
"""

EXTRA_INFRA = [
    ("quota", r"credit usage limit|upgrade your subscription|reached your .{0,20}limit"),
    ("stream_idle", r"model stream idle timeout|ModelStreamIdleTimeoutError|ETIMEDOUT|first payload timeout"),
]


def classify_infra(*texts):
    blob = "\n".join(t for t in texts if t)
    hit = detect_infra_failure(blob)
    if hit:
        return hit
    for kind, pat in EXTRA_INFRA:
        m = re.search(pat, blob, re.IGNORECASE)
        if m:
            return kind, blob[m.start():m.start()+200]
    return None


def crash_report(sm):
    bar = "=" * 70
    out = [f"\n{bar}", "STOP. The index.html currently in this directory DOES NOT RUN.",
           "This was verified in a real headless browser just now, after your last edit:", bar,
           f"  {sm['reason']}"]
    errs = (sm.get("errors") or []) + (sm.get("console_errors") or [])
    if errs:
        out.append("\nExact runtime errors, with stack traces:")
        for e in errs[:5]:
            out += [f"  {ln}" for ln in str(e).splitlines()[:6]]
    out += ["", "FIX THIS BEFORE ADDING ANYTHING NEW.", bar, ""]
    return "\n".join(out)


def split_sections(text):
    matches = list(SECTION_RE.finditer(text))
    if not matches:
        return {}
    sections = {}
    for i, m in enumerate(matches):
        num = int(m.group(1))
        start = m.start()
        end = matches[i+1].start() if i+1 < len(matches) else len(text)
        sections[num] = text[start:end]
    return sections


def build_milestone_text(full_text, milestone, all_milestones, ms_index):
    """Build the prompt text for a single milestone from the full suite text."""
    sections = split_sections(full_text)
    state_hits = [n for n, t in sections.items() if STATE_ASSIGN_RE.search(t)]
    state_sec = state_hits[0] if state_hits else None

    # Preamble: everything before the first numbered section
    first_sec_start = min(m.start() for m in SECTION_RE.finditer(full_text))
    preamble = full_text[:first_sec_start]

    # This milestone's sections
    ms_sections = milestone["sections"]
    parts = [preamble]
    for n in ms_sections:
        if n in sections:
            parts.append(sections[n])

    # Regenerate state section with only cumulative fields up to this milestone
    if state_sec and state_sec in sections:
        cumulative_fields = set()
        for i in range(ms_index + 1):
            cumulative_fields.update(all_milestones[i].get("state_fields", []))
        # Extract the state block and filter fields
        state_text = sections[state_sec]
        m = re.search(r'(window\.__arena_state\s*=\s*\{)', state_text)
        if m:
            # Rebuild with only cumulative fields
            field_lines = []
            for line in state_text.splitlines():
                fm = re.match(r'\s*(\w+)\s*:', line.strip())
                if fm and fm.group(1) in cumulative_fields:
                    field_lines.append(line)
            if field_lines:
                header = state_text[:state_text.find('{')+1]
                footer = "\n}\n```"
                parts.append(header + "\n" + "\n".join(field_lines) + footer)

    return "\n".join(parts)


def filter_suite_for_milestone(suite, milestone):
    """Return a copy of suite with assets filtered to this milestone's visible set."""
    import copy
    filtered = copy.deepcopy(suite)
    ms_assets = set(milestone.get("assets", []))
    if ms_assets and "assets" in filtered:
        filtered["assets"] = {k: v for k, v in filtered["assets"].items() if k in ms_assets}
    return filtered


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


async def main(suite_id, harness, gen_timeout, judge_timeout, judge_harness, retries, use_smoke):
    OUT = Path(__file__).parent / "artifacts" / f"exp_{suite_id}"
    OUT.mkdir(parents=True, exist_ok=True)

    TASK_ID = f"lh_exp_{suite_id}"
    RUN_ID = "ws"
    GIT_DIR = OUT / "ws.git"
    task_dir = settings.sandbox_dir / TASK_ID
    ws = task_dir / RUN_ID
    shots = task_dir / "screenshots"
    for d in (ws, shots):
        d.mkdir(parents=True, exist_ok=True)

    suite = get_suite(suite_id)
    entry = suite["prompts"][0]
    all_criteria = entry["criteria"]
    full_prompt = build_prompt_with_assets(suite, entry)
    full_text = entry["text"]

    # Import and use split_milestones (runs 4 validation checks)
    from probe_longhorizon.milestones import split_milestones, MilestoneSpecError
    spec = entry.get("milestones")
    try:
        milestones = split_milestones(entry, spec)
    except MilestoneSpecError as e:
        print(f"FATAL: suite {suite_id} fails milestone validation: {e}")
        sys.exit(1)

    # Lint gate: run task_admission and refuse on ERRORs (unless --force)
    if not getattr(main, '_force', False):
        from probe_longhorizon.task_admission import audit_suite
        result = audit_suite(suite_id, suite)
        errors = [i for i in result["issues"] if i.sev == "E"]
        if errors:
            print(f"FATAL: suite {suite_id} has {len(errors)} ERROR-level lint violations:")
            for e in errors[:10]:
                print(f"  {e}")
            print("Fix these or pass --force to override.")
            sys.exit(1)

    import app.services.executor as executor_mod
    executor_mod.CONTINUE_PROMPT = MILESTONE_PROMPT

    env = {**os.environ,
           "GIT_DIR": str(GIT_DIR.resolve()),
           "GIT_WORK_TREE": str(ws.resolve()),
           "GIT_AUTHOR_NAME": "exp", "GIT_AUTHOR_EMAIL": "exp@local",
           "GIT_COMMITTER_NAME": "exp", "GIT_COMMITTER_EMAIL": "exp@local",
           "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}

    def git(*args, check=True):
        r = subprocess.run(["git", *args], env=env, capture_output=True, text=True)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {args} failed: {r.stderr.strip()}")
        return r.stdout

    git("init", "-q")
    log(f"suite={suite_id} harness={harness} judge={judge_harness}")
    log(f"milestones: {[m['id'] for m in milestones]}; judging all {len(all_criteria)} criteria")

    report = {"harness": harness, "judge_harness": judge_harness, "suite": suite_id,
              "task_id": TASK_ID, "run_id": RUN_ID,
              "milestones": [{k: m.get(k) for k in ("id", "title", "sections", "criteria", "state_fields")}
                             for m in milestones],
              "one_shot_prompt_chars": len(full_prompt), "checkpoints": []}
    report_path = OUT / "report.json"

    def save():
        report_path.write_text(json.dumps(report, indent=2, default=str))

    for j, ms in enumerate(milestones):
        cp = j + 1
        ms_text = build_milestone_text(full_text, ms, milestones, j)
        ms_suite = filter_suite_for_milestone(suite, ms)
        ms_prompt = build_prompt_with_assets(ms_suite, {**entry, "text": ms_text})
        rec = {"checkpoint": cp, "milestone_id": ms["id"], "prompt_chars": len(ms_prompt),
               "state_fields_cumulative": ms.get("state_fields"),
               "assets_visible": sorted((ms_suite.get("assets") or {}).keys())}
        (OUT / f"cp{cp}_prompt.md").write_text(ms_prompt)

        log(f"=== checkpoint {cp}/{len(milestones)}: {ms['id']} — generating ===")
        index = ws / "index.html"
        rec["attempts"] = []
        task_text = ms_prompt
        smoke = None

        for attempt in range(1, retries + 2):
            t0 = time.time()
            if j == 0 and attempt == 1:
                res = await execute_harness(harness, task_text, ws, timeout=gen_timeout,
                                            run_id=f"exp_cp{cp}a{attempt}")
            else:
                res = await continue_harness(harness, task_text, ws, timeout=gen_timeout,
                                             run_id=f"exp_cp{cp}a{attempt}")
            gen = {k: res.get(k) for k in ("success", "error", "generation_time_ms", "metrics", "files_created")}
            gen["stdout_tail"] = (res.get("stdout_tail") or "")[-1500:]
            gen["stderr_tail"] = (res.get("stderr_tail") or "")[-800:]
            gen["attempt"] = attempt
            gen["artifact_present"] = index.exists()
            gen["infra"] = classify_infra(res.get("stdout_tail"), res.get("stderr_tail"), res.get("error"))
            rec["attempts"].append(gen)
            log(f"  gen attempt {attempt} in {time.time()-t0:.0f}s success={res.get('success')} "
                f"artifact={gen['artifact_present']} infra={gen['infra']}")

            if not gen["artifact_present"]:
                if attempt <= retries:
                    log(f"  no index.html -> retrying (attempt {attempt+1}/{retries+1})")
                continue

            if not use_smoke:
                break
            smoke = await smoke_check(f"http://127.0.0.1:{settings.server_port}/sandbox/{TASK_ID}/{RUN_ID}/index.html")
            gen["smoke"] = smoke
            log(f"  SMOKE alive={smoke['alive']} frames={smoke['frames']} draws={smoke['draw_calls']}")
            if smoke["alive"]:
                break
            for e in (smoke.get("errors", []) + smoke.get("console_errors", []))[:3]:
                log(f"      {str(e).splitlines()[0][:160]}")
            if attempt <= retries:
                task_text = ms_prompt + crash_report(smoke)
                log(f"  DEAD -> feeding stack back (attempt {attempt+1}/{retries+1})")

        rec["smoke"] = smoke
        if not rec["attempts"][-1]["artifact_present"]:
            rec["chain_aborted"] = True
            rec["abort_reason"] = f"no index.html after {retries+1} attempts"
            log(f"  ABORTING: {rec['abort_reason']}")
            report["checkpoints"].append(rec)
            save()
            return

        # Git commit
        rec["index_bytes"] = index.stat().st_size if index.exists() else 0
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", f"cp{cp} {ms['id']}")
        rec["git_sha"] = git("rev-parse", "--short", "HEAD").strip()
        if cp > 1:
            rec["diff_stat"] = git("diff", "--stat", "HEAD~1", "HEAD").strip()
        else:
            rec["diff_stat"] = git("show", "--stat", "--format=", "HEAD").strip()
        log(f"  commit {rec['git_sha']} index={rec['index_bytes']}B\n{rec['diff_stat']}")

        if index.exists():
            shutil.copy2(index, OUT / f"cp{cp}_index.html")

        # Judge
        url = f"http://127.0.0.1:{settings.server_port}/sandbox/{TASK_ID}/{RUN_ID}/index.html"
        log(f"=== checkpoint {cp}: judging all {len(all_criteria)} criteria ===")
        t0 = time.time()
        try:
            from app.services.deprecated.judge import judge_run

            rows = await judge_run(html_url=url, criteria=all_criteria, prompt=full_prompt,
                                   model_id=f"cp{cp}", screenshot_dir=shots,
                                   sandbox_html_path=index, judge_harness_id=judge_harness,
                                   timeout=judge_timeout)
            rec["judge"] = rows
            ev = [r for r in rows if r["evidence_type"] != "not_evaluated"]
            rec["judge_summary"] = {"judged": len(ev), "passed": sum(1 for r in ev if r["passed"]),
                                    "not_evaluated": len(rows) - len(ev)}
            log(f"  judged in {time.time()-t0:.0f}s: "
                f"{rec['judge_summary']['passed']}/{rec['judge_summary']['judged']} passed")
            for r in rows:
                mark = "PASS" if r["passed"] else ("n/a" if r["evidence_type"] == "not_evaluated" else "FAIL")
                log(f"    {mark}  {r['criterion_id']}")
        except JudgeUnmeasurable as e:
            rec["judge"] = None
            rec["judge_unmeasurable"] = str(e)
            log(f"  JUDGE UNMEASURABLE: {e}")

        report["checkpoints"].append(rec)
        save()

    report["git_log"] = git("log", "--oneline", "--stat").strip()
    save()
    log(f"done -> {report_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Historical whole-run judge experiment.")
    ap.add_argument("--allow-legacy-judge", action="store_true", required=True,
                    help="Enable the deprecated judge for historical reproduction")
    ap.add_argument("--suite", required=True)
    ap.add_argument("--harness", default="qoderclicn+default")
    ap.add_argument("--judge-harness", default="qwencli+qwen3.7-plus")
    ap.add_argument("--gen-timeout", type=int, default=3600)
    ap.add_argument("--judge-timeout", type=int, default=1800)
    ap.add_argument("--no-smoke", action="store_true")
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--force", action="store_true",
                    help="Skip lint gate (run even with ERROR-level violations)")
    a = ap.parse_args()
    main._force = a.force
    asyncio.run(main(a.suite, a.harness, a.gen_timeout, a.judge_timeout,
                     a.judge_harness, a.retries, not a.no_smoke))
