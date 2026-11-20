"""Deprecated whole-run judge probe: one suite x one harness x 4 milestones.

What it answers (the two signals from step 4 of the plan):
  A. does the agent EDIT index.html incrementally, or REWRITE it wholesale each milestone?
  B. do milestone 1's criteria still pass at checkpoint 4?

Everything lands in probe_longhorizon/artifacts/. Nothing touches data/arena.db.
"""
import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings                                    # noqa: E402
from app.services import executor                                  # noqa: E402
from app.services.executor import execute_harness, continue_harness  # noqa: E402
from app.services.scoring import JudgeUnmeasurable                  # noqa: E402
from app.services.suite_runner import get_suite, build_prompt_with_assets  # noqa: E402
from probe_longhorizon.milestones import (split_milestones, suite_for_milestone,  # noqa: E402
                                          RACING_MILESTONES)
from probe_longhorizon.smoke import smoke_check, label_chain                  # noqa: E402

TASK_ID = "lh_probe_racing"
RUN_ID = "ws"
OUT = Path(__file__).parent / "artifacts"
GIT_DIR = OUT / "ws.git"          # kept OUTSIDE the workspace so .git never reaches the judge

# qoderclicn kills the model stream after 300s of no data (default streamIdleTimeoutMs=300000,
# found in the binary alongside the env override below). A hard 3D generation task blows past
# that, and the CLI then exits 1 with an EMPTY workspace — which executor.py records as
# "No index.html generated", i.e. indistinguishable from the model being incapable.
os.environ.setdefault("QODER_MODEL_STREAM_IDLE_TIMEOUT_MS", "600000")

# Neither of the two infra failures this probe actually hit is matched by
# app.services.scoring.detect_infra_failure() — verified, both return None. These are the
# missing signatures; they belong in _INFRA_PATTERNS before the main experiment.
PROBE_INFRA_PATTERNS = [
    ("quota", r"credit usage limit|upgrade your subscription|reached your .{0,20}limit"),
    ("stream_idle", r"model stream idle timeout|ModelStreamIdleTimeoutError|ETIMEDOUT"
                    r"|first payload timeout"),
]


def classify_infra(*texts: str | None) -> tuple[str, str] | None:
    """Infra-vs-model triage on generation output. Extends the shipped detector."""
    from app.services.scoring import detect_infra_failure
    import re as _re
    blob = "\n".join(t for t in texts if t)
    hit = detect_infra_failure(blob)
    if hit:
        return hit
    for kind, pat in PROBE_INFRA_PATTERNS:
        m = _re.search(pat, blob, _re.IGNORECASE)
        if m:
            s = blob.rfind("\n", 0, m.start()) + 1
            e = blob.find("\n", m.end())
            return kind, blob[s: e if e != -1 else None].strip()[:300]
    return None

# executor.CONTINUE_PROMPT is phrased for bug-fixing ("The previous attempt had issues").
# Additive milestones need different framing. Rather than edit executor.py during a probe, swap
# the module constant — this IS the MILESTONE_PROMPT template that §5 says needs to be added.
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


def crash_report(sm: dict) -> str:
    """Turn a failed smoke check into the feedback the agent otherwise never gets.

    The agent's loop has run_shell_command and Playwright is installed, so it CAN open the page --
    but nothing forces it to, and in the milestone run it never did. A pre-paint TypeError
    therefore survived every later round (cp1:863 -> cp4:966, four rounds, 461 lines piled on a
    corpse). This is what makes it impossible to ignore.

    NOTE: using this makes the run the E2 FEEDBACK arm, not the blind arm. The two conditions are
    different experiments and their results must not be pooled.
    """
    bar = "=" * 70
    out = [f"\n{bar}",
           "STOP. The index.html currently in this directory DOES NOT RUN.",
           "This was verified in a real headless browser just now, after your last edit:",
           bar,
           f"  {sm['reason']}"]
    errs = (sm.get("errors") or []) + (sm.get("console_errors") or [])
    if errs:
        out.append("\nExact runtime errors, with stack traces (file:line refers to YOUR file):")
        for e in errs[:5]:
            out += [f"  {ln}" for ln in str(e).splitlines()[:6]]
    out += ["",
            "FIX THIS BEFORE ADDING ANYTHING NEW. Nothing renders until it is fixed, so any",
            "further feature work lands on a page that shows a black screen.",
            "",
            "Then VERIFY IT YOURSELF rather than assuming: load the page in a headless browser",
            "and confirm BOTH that requestAnimationFrame is ticking AND that WebGL draw calls are",
            "non-zero. A rAF loop that ticks while the renderer never draws is still a black",
            "screen, so check both numbers. Do not report success until you have seen them.",
            bar, ""]
    return "\n".join(out)


def git(*args: str, check: bool = True) -> str:
    env = {**os.environ,
           "GIT_DIR": str(GIT_DIR.resolve()),
           "GIT_WORK_TREE": str((settings.sandbox_dir / TASK_ID / RUN_ID).resolve()),
           "GIT_AUTHOR_NAME": "probe", "GIT_AUTHOR_EMAIL": "probe@local",
           "GIT_COMMITTER_NAME": "probe", "GIT_COMMITTER_EMAIL": "probe@local",
           "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    r = subprocess.run(["git", *args], env=env, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args} failed: {r.stderr.strip()}")
    return r.stdout


def log(msg: str):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


async def main(harness: str, gen_timeout: int, judge_timeout: int, judge_harness: str,
               retries: int, use_smoke: bool = True):
    task_dir = settings.sandbox_dir / TASK_ID
    ws = task_dir / RUN_ID
    shots = task_dir / "screenshots"
    for d in (OUT, ws, shots):
        d.mkdir(parents=True, exist_ok=True)

    suite = get_suite("racing_time_trial")
    entry = suite["prompts"][0]
    milestones = split_milestones(entry, RACING_MILESTONES)
    all_criteria = entry["criteria"]                       # judge ALL 8 at every checkpoint
    full_prompt = build_prompt_with_assets(suite, entry)   # the one-shot spec, for reference

    executor.CONTINUE_PROMPT = MILESTONE_PROMPT
    git("init", "-q")
    log(f"harness={harness} judge={judge_harness} ws={ws}")
    log(f"milestones: {[m['id'] for m in milestones]}; judging all {len(all_criteria)} criteria "
        f"at every checkpoint")

    report = {"harness": harness, "judge_harness": judge_harness, "suite": "racing_time_trial",
              "task_id": TASK_ID, "run_id": RUN_ID,
              "milestones": [{k: m[k] for k in ("id", "title", "sections", "criteria")}
                             for m in milestones],
              "one_shot_prompt_chars": len(full_prompt), "checkpoints": []}
    report_path = OUT / "report.json"

    def save():
        report_path.write_text(json.dumps(report, indent=2, default=str))

    for j, ms in enumerate(milestones):
        cp = j + 1
        # Milestone task text goes through the SAME builder as one-shot, so system_constraints is
        # re-sent every round (the agent has no cross-turn memory). The suite is filtered per
        # milestone first: passing the FULL suite here re-sends all 4 assets every round, which
        # silently undoes half the anti-leak fix (m1 would learn about ghost_car and boost_pad
        # from the asset manifest even though section 4 was withheld).
        ms_suite = suite_for_milestone(suite, RACING_MILESTONES, j)
        ms_prompt = build_prompt_with_assets(ms_suite, {**entry, "text": ms["text"]})
        rec = {"checkpoint": cp, "milestone_id": ms["id"], "prompt_chars": len(ms_prompt),
               "state_fields_cumulative": ms.get("state_fields_cumulative"),
               "assets_visible": sorted((ms_suite.get("assets") or {}).keys())
               if isinstance(ms_suite.get("assets"), dict) else ms_suite.get("assets")}
        (OUT / f"cp{cp}_prompt.md").write_text(ms_prompt)

        n = [0]

        async def on_output(line: str, _n=n, _cp=cp):
            _n[0] += 1
            if _n[0] % 200 == 0:
                log(f"  cp{_cp} .. {_n[0]} stdout lines")

        log(f"=== checkpoint {cp}/{len(milestones)}: {ms['id']} — generating ===")
        index = ws / "index.html"
        rec["attempts"] = []
        res = None
        task_text = ms_prompt            # grows a crash report when a round comes back dead
        smoke = None
        for attempt in range(1, retries + 2):
            t0 = time.time()
            # execute_harness only on the very first attempt of the very first round. Any retry
            # must CONTINUE (fix the file that exists) rather than start over -- a retry that
            # rewrites from scratch destroys the incremental-edit signal we are trying to measure.
            if j == 0 and attempt == 1:
                res = await execute_harness(harness, task_text, ws, timeout=gen_timeout,
                                            run_id=f"probe_cp{cp}a{attempt}", on_output=on_output)
            else:
                res = await continue_harness(harness, task_text, ws, timeout=gen_timeout,
                                             run_id=f"probe_cp{cp}a{attempt}", on_output=on_output)
            gen = {k: res.get(k) for k in
                   ("success", "error", "generation_time_ms", "metrics", "files_created")}
            gen["stdout_tail"] = (res.get("stdout_tail") or "")[-1500:]
            gen["stderr_tail"] = (res.get("stderr_tail") or "")[-800:]
            gen["attempt"] = attempt
            # The ONLY thing that matters for chain validity is whether the artifact exists.
            gen["artifact_present"] = index.exists()
            gen["infra"] = classify_infra(res.get("stdout_tail"), res.get("stderr_tail"),
                                          res.get("error"))
            rec["attempts"].append(gen)
            log(f"  gen attempt {attempt} in {time.time()-t0:.0f}s success={res.get('success')} "
                f"artifact={gen['artifact_present']} infra={gen['infra']} "
                f"err={res.get('error')} files={res.get('files_created')}")
            if not gen["artifact_present"]:
                if attempt <= retries:
                    log(f"  no index.html -> retrying checkpoint {cp} "
                        f"(attempt {attempt+1}/{retries+1})")
                continue

            # ── liveness gate: 2.5s, vs ~74s for the judge session it protects ──
            # Without this the chain builds on a corpse: the same pre-paint TypeError survived
            # four rounds while 461 lines piled on top, because the agent never looks at the page.
            if not use_smoke:
                break
            smoke = await smoke_check(f"http://127.0.0.1:{settings.server_port}"
                                      f"/sandbox/{TASK_ID}/{RUN_ID}/index.html")
            gen["smoke"] = smoke
            log(f"  SMOKE alive={smoke['alive']} http={smoke['http_status']} "
                f"frames={smoke['frames']} draws={smoke['draw_calls']}"
                + ("" if smoke["alive"] else f"  reason={smoke['reason']}"))
            if smoke["alive"]:
                break
            for e in (smoke["errors"] + smoke["console_errors"])[:3]:
                log(f"      {e.splitlines()[0][:160]}")
            if attempt <= retries:
                # Hand the agent the one thing it otherwise cannot obtain: proof of the crash,
                # with the stack. This is the E2 FEEDBACK condition, not the blind condition.
                task_text = ms_prompt + crash_report(smoke)
                log(f"  DEAD -> feeding the stack back and retrying checkpoint {cp} "
                    f"(attempt {attempt+1}/{retries+1})")
        rec["generation"] = rec["attempts"][-1]
        rec["smoke"] = smoke

        # A checkpoint with no artifact must NOT be judged. The dev server returns 404 with a
        # 9-byte "Not found" body, Playwright treats that as a successful navigation
        # (judge.py:509 ignores page.goto's return value), and the judge dutifully marks all 8
        # criteria FAIL. In a chain that fabricates a catastrophic regression out of one stall.
        if not rec["generation"]["artifact_present"]:
            rec["judge"] = None
            rec["chain_aborted"] = True
            rec["abort_reason"] = (f"no index.html after {retries+1} attempt(s); "
                                   f"infra={rec['generation']['infra']}")
            log(f"  ABORTING CHAIN: {rec['abort_reason']}  (not judging a 404)")
            report["checkpoints"].append(rec)
            report["aborted_at_checkpoint"] = cp
            save()
            return

        # ── git commit: signal A lives here ──
        rec["index_bytes"] = index.stat().st_size if index.exists() else 0
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", f"cp{cp} {ms['id']}")
        rec["git_sha"] = git("rev-parse", "--short", "HEAD").strip()
        if cp == 1:
            rec["diff_stat"] = git("show", "--stat", "--format=", "HEAD").strip()
            rec["diff_numstat"] = git("show", "--numstat", "--format=", "HEAD").strip()
        else:
            rec["diff_stat"] = git("diff", "--stat", "HEAD~1", "HEAD").strip()
            rec["diff_numstat"] = git("diff", "--numstat", "HEAD~1", "HEAD").strip()
            # Similarity of index.html across the commit: low % => wholesale rewrite.
            rec["index_similarity"] = git(
                "diff", "--find-copies-harder", "-M01%", "--summary",
                "HEAD~1", "HEAD", "--", "index.html").strip()
        log(f"  commit {rec['git_sha']} index={rec['index_bytes']}B\n{rec['diff_stat']}")

        if index.exists():
            shutil.copy2(index, OUT / f"cp{cp}_index.html")

        # ── judge: signal B lives here. All 8 criteria, every checkpoint. ──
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
                f"{rec['judge_summary']['passed']}/{rec['judge_summary']['judged']} passed"
                f" ({rec['judge_summary']['not_evaluated']} not evaluated)")
            for r in rows:
                mark = "PASS" if r["passed"] else ("n/a " if r["evidence_type"] == "not_evaluated" else "FAIL")
                log(f"    {mark}  {r['criterion_id']}")
        except JudgeUnmeasurable as e:
            # unmeasurable is NOT a 0.0 the model earned — record it as such.
            rec["judge"] = None
            rec["judge_unmeasurable"] = {"kind": getattr(e, "kind", str(e)), "detail": str(e)}
            log(f"  JUDGE UNMEASURABLE: {e}")

        report["checkpoints"].append(rec)
        save()

    report["git_log"] = git("log", "--oneline", "--stat").strip()
    save()
    log(f"done -> {report_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Historical whole-run judge probe.")
    ap.add_argument("--allow-legacy-judge", action="store_true", required=True,
                    help="Enable the deprecated judge for historical reproduction")
    ap.add_argument("--harness", default="qoderclicn+default")
    ap.add_argument("--judge-harness", default="qwencli+qwen3.7-plus")
    ap.add_argument("--gen-timeout", type=int, default=1800)
    ap.add_argument("--judge-timeout", type=int, default=1800)
    ap.add_argument("--no-smoke", action="store_true",
                    help="skip the liveness gate -> this is the BLIND arm (run 3's condition)")
    ap.add_argument("--retries", type=int, default=2,
                    help="retries per checkpoint when generation leaves no index.html")
    a = ap.parse_args()
    asyncio.run(main(a.harness, a.gen_timeout, a.judge_timeout, a.judge_harness, a.retries,
                     use_smoke=not a.no_smoke))
