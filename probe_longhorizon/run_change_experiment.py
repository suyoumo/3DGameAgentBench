"""Deprecated change-suite whole-run judge experiment (CHANGE_PROTOCOL.md §4).

Adapted from run_experiment.py. Instead of slicing a frozen prompt into milestones,
this runs a change suite's author-written multi-turn user-message sequence
(`changes`: build → add / modify / remove). Per checkpoint k:

  generate → smoke (+crash_report feedback) → judge active_criteria(k)
  → absence checks (deterministic via assert_engine, agent-mode as pseudo
  criteria folded into judge_run) → git commit → index.html diff metric
  → stalled detection.

Usage:
  python run_change_experiment.py --allow-legacy-judge --suite ez_breakout_change --harness qoderclicn+default
"""
import argparse
import asyncio
import difflib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings, browser_launch_args
from app.services.executor import execute_harness, continue_harness
from app.services.scoring import JudgeUnmeasurable
from app.services.suite_runner import get_suite, build_prompt_with_assets
from probe_longhorizon.smoke import smoke_check
from probe_longhorizon.run_experiment import classify_infra, crash_report
from probe_longhorizon.change_spec import (
    ChangeSpecError,
    is_change_suite,
    load_changes,
    active_criteria,
    new_ids,
    regression_ids,
    absence_assertions,
    render_state_contract,
)
from probe_longhorizon.change_scoring import checkpoint_score, trajectory_score

# ── Continuation templates, one tone per turn type (protocol §4.1) ───────────
# Executor fills {feedback} and {sandbox_path} (see app.services.executor
# .continue_harness); keep those the ONLY placeholders in these strings.

CHANGE_PROMPT_ADD = """You are continuing work on an EXISTING project in {sandbox_path}/.

The project already contains working code from earlier rounds. Before writing anything:
1. List the files in {sandbox_path}/ and READ {sandbox_path}/index.html to see what is already built.

The user has a NEW requirement (below). ADD it on top of what is already there.

HARD RULES:
- Do NOT rewrite index.html from scratch. Make incremental edits to the existing file.
- Do NOT remove, disable, or break any feature that already works.
- Keep the same technical stack, the same import map, and the same window.__arena_state object —
  ADD new fields to it, do not replace it.
- The main file must remain {sandbox_path}/index.html

{feedback}
"""

CHANGE_PROMPT_MODIFY = """You are continuing work on an EXISTING project in {sandbox_path}/.

The project already contains working code from earlier rounds. Before writing anything:
1. List the files in {sandbox_path}/ and READ {sandbox_path}/index.html to see what is already built.

The user has CHANGED a requirement (below). You MUST modify the existing behavior so it meets
the new requirement, EVEN IF that contradicts what you implemented before — the user's new
message overrides your old implementation. Every requirement the user did NOT mention stays
exactly as it is.

HARD RULES:
- Do NOT rewrite index.html from scratch. Make incremental edits to the existing file.
- Change ONLY the behavior the user's new message covers; do not break or alter anything else.
- Keep the same technical stack, the same import map, and the same window.__arena_state object —
  update field semantics if the new requirement says so, but do not drop unrelated fields.
- The main file must remain {sandbox_path}/index.html

{feedback}
"""

CHANGE_PROMPT_REMOVE = """You are continuing work on an EXISTING project in {sandbox_path}/.

The project already contains working code from earlier rounds. Before writing anything:
1. List the files in {sandbox_path}/ and READ {sandbox_path}/index.html to see what is already built.

The user has WITHDRAWN a requirement (below). REMOVE that feature completely:
- Delete the feature's code AND its window.__arena_state fields.
- Do NOT leave dead code that fakes the removed state (e.g. freezing a field to a constant so
  the telemetry still shows it) — a removed feature has no state to report.
- Every feature the user did NOT withdraw must keep working exactly as before.

HARD RULES:
- Do NOT rewrite index.html from scratch. Make incremental edits to the existing file.
- Keep the same technical stack, the same import map, and the same window.__arena_state object —
  delete the withdrawn fields from it, keep every other field.
- The main file must remain {sandbox_path}/index.html

{feedback}
"""

CHANGE_PROMPTS = {
    "build": CHANGE_PROMPT_ADD,      # only used for k=0 smoke retries
    "add": CHANGE_PROMPT_ADD,
    "modify": CHANGE_PROMPT_MODIFY,
    "remove": CHANGE_PROMPT_REMOVE,
}

# difflib similarity below this means the model rewrote index.html wholesale
# instead of incrementally editing — recorded, not punished in the score.
FULL_REWRITE_THRESHOLD = 0.5


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _golden_replay_fresh(suite_id):
    """golden_replay 报告存在、overall=PASS、且 suite_sha1 与当前 suite.json 一致。

    报告 sha 陈旧（改了判据/需求没重跑 replay）视为未验证——拿旧验证挡新风险
    比没有验证更糟。golden_replay 本身免模型，重跑成本是分钟级浏览器时间。
    """
    import hashlib
    rp = Path(__file__).parent / "artifacts" / "golden_replay" / f"{suite_id}.json"
    if not rp.exists():
        return False
    try:
        rep = json.loads(rp.read_text())
    except Exception:
        return False
    raw = (ROOT / "benchmarks" / suite_id / "suite.json").read_text()
    cur = hashlib.sha1(raw.encode()).hexdigest()[:12]
    return rep.get("overall") == "PASS" and rep.get("suite_sha1") == cur


def _admission_preflight(suite_id):
    """mutation/flake 的 per-suite 结构化产物新鲜度快照 → {gate: pass|fail|stale|missing}。

    golden replay 已是硬门（_golden_replay_fresh）；这两道默认只警告——研究性实验
    仍放行，但 A-合格入榜需要全部 pass+fresh（suite_admission.py 的 canonical verdict
    是唯一入榜判据）。--strict-admission 把警告升级为硬拦。
    """
    import hashlib
    raw = (ROOT / "benchmarks" / suite_id / "suite.json").read_text()
    cur = hashlib.sha1(raw.encode()).hexdigest()[:12]

    def _load(p):
        try:
            return json.loads(p.read_text()) if p.exists() else None
        except Exception:
            return None

    def _status(rep, ok_overalls):
        if rep is None:
            return "missing"
        if rep.get("suite_sha1") != cur:
            return "stale"
        return "pass" if rep.get("overall") in ok_overalls else "fail"

    art = Path(__file__).parent / "artifacts"
    out = {
        "mutation": _status(_load(art / "admission" / suite_id / "mutation_gate.json"), ("PASS",)),
        "flake": _status(_load(art / "flake_check" / f"{suite_id}.json"), ("STABLE",)),
    }
    if out["flake"] == "missing":
        # flake 报告的另一个合法住所：golden_replay --flake N 嵌进 replay 报告的 flake 段
        # （新鲜度跟随父报告的 suite_sha1）。
        rep = _load(art / "golden_replay" / f"{suite_id}.json")
        if rep and rep.get("suite_sha1") == cur and isinstance(rep.get("flake"), dict):
            fl = rep["flake"]
            out["flake"] = "pass" if fl.get("overall") == "STABLE" and not fl.get("flaky_count") else "fail"
    return out


def visible_assets(changes, k):
    """Cumulative asset keys visible through turn k (changes' `assets` are cumulative)."""
    out = set()
    for t in changes[:k + 1]:
        out.update(t.get("assets") or [])
    return out


def filter_suite_for_turn(suite, changes, k):
    """Return a copy of suite with assets filtered to the cumulative visible set at turn k."""
    import copy
    filtered = copy.deepcopy(suite)
    visible = visible_assets(changes, k)
    if visible and "assets" in filtered:
        filtered["assets"] = {key: v for key, v in filtered["assets"].items() if key in visible}
    return filtered


def absence_pseudo_criterion(a):
    """Wrap an agent-mode absence assertion as a judge criterion (protocol §4.3).

    The judge plays the game and confirms the withdrawn behavior is gone; deterministic
    absence assertions are handled separately by _run_det.
    """
    goals = "; ".join(s.get("goal", "") for s in (a.get("setup") or []) if s.get("goal"))
    return {
        "id": f"absent:{a.get('id', 'unknown')}",
        "description": ("该功能已被用户撤回，验证它不存在。"
                        f"撤回前的行为：{goals or a.get('id')}。"
                        "若该行为/特效仍可观察到则 FAIL；确认它已不存在（且其余功能正常）则 PASS。"),
        "check_type": "visual",
        "verification_hint": goals or "Verify the withdrawn feature no longer appears.",
    }


async def _run_det(url, assertions):
    """Run deterministic absence assertions against `url` in a fresh headless browser.

    One browser for the whole batch; each assertion goes through
    probe_longhorizon.assert_engine.run_assertion. Never raises on a single bad
    assertion: an engine error is recorded as UNVERIFIED so one broken check cannot
    silently zero the rem component.
    """
    from playwright.async_api import async_playwright
    from probe_longhorizon.assert_engine import run_assertion

    results = []
    if not assertions:
        return results
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=settings.playwright_headless,
                                           args=browser_launch_args())
        try:
            page = await (await browser.new_context(
                viewport={"width": settings.playwright_viewport_width,
                          "height": settings.playwright_viewport_height})).new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            for a in assertions:
                try:
                    results.append(await run_assertion(page, a))
                except Exception as e:
                    results.append({"assertion_id": a.get("id", "unknown"),
                                    "verdict": "UNVERIFIED",
                                    "reason": f"runner_error: {type(e).__name__}: {e}"})
        finally:
            await browser.close()
    return results


async def main(suite_id, harness, gen_timeout, judge_timeout, judge_harness, retries, use_smoke):
    OUT = Path(__file__).parent / "artifacts" / f"change_exp_{suite_id}"
    OUT.mkdir(parents=True, exist_ok=True)

    TASK_ID = f"lh_change_{suite_id}"
    RUN_ID = "ws"
    GIT_DIR = OUT / "ws.git"
    task_dir = settings.sandbox_dir / TASK_ID
    ws = task_dir / RUN_ID
    shots = task_dir / "screenshots"
    for d in (ws, shots):
        d.mkdir(parents=True, exist_ok=True)

    suite = get_suite(suite_id)
    entry = suite["prompts"][0]

    # Change-suites only — milestone suites belong to run_experiment.py.
    if not is_change_suite(entry):
        print(f"FATAL: suite {suite_id} is not a change suite (prompt entry has no 'changes'). "
              f"Use run_experiment.py for milestone suites.")
        sys.exit(1)
    try:
        changes = load_changes(entry)
    except ChangeSpecError as e:
        print(f"FATAL: suite {suite_id} fails change-spec validation: {e}")
        sys.exit(1)

    # Lint gate: run task_admission and refuse on ERRORs (unless --force)
    # Golden 门（2026-08-01 顺序修正，TASK_TAXONOMY v1.1 §5）：golden replay 未过的题
    # 禁止跑实验——replay 免模型零成本，没有道理排在烧机时的实验后面。
    # 旧行为（2026-07-30 定的"R11 拦入榜不拦实验"）已废：14 道占位 golden 题因此
    # 花了机时却全部不能入榜。--force 仍放行但 report 标 golden_validated=false。
    golden_validated = _golden_replay_fresh(suite_id)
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
        if not golden_validated:
            print(f"FATAL: suite {suite_id} 的 golden replay 未通过或报告陈旧"
                  f"（suite.json 已变更但 replay 未重跑）——先跑：\n"
                  f"  .venv/bin/python probe_longhorizon/golden_replay.py --suite {suite_id}\n"
                  f"PASS 后再跑实验（--force 可强行跳过，report 标 golden_validated=false，禁止入榜）")
            sys.exit(1)

    # Admission 快照：mutation/flake 缺失或过期默认只 WARNING（研究性实验放行），
    # --strict-admission 升级为硬拦。A-合格入榜以 suite_admission.py 的 verdict 为准。
    admission_preflight = _admission_preflight(suite_id)
    _not_ok = {k: v for k, v in admission_preflight.items() if v != "pass"}
    if _not_ok:
        _msg = ", ".join(f"{k}={v}" for k, v in sorted(_not_ok.items()))
        if getattr(main, '_strict_admission', False):
            print(f"FATAL: --strict-admission 下 admission 门未齐：{_msg}\n"
                  f"  补跑：\n"
                  f"  .venv/bin/python probe_longhorizon/mutation_gate.py --suite {suite_id}\n"
                  f"  .venv/bin/python probe_longhorizon/golden_replay.py --suite {suite_id} --flake 5\n"
                  f"然后 suite_admission.py --suite {suite_id} 查 canonical verdict")
            sys.exit(1)
        print(f"WARNING: admission 门未齐（{_msg}）——实验放行，但该题不能入榜"
              f"（A-合格需 mutation/flake 全部 pass+fresh，见 suite_admission.py verdict）")

    import app.services.executor as executor_mod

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
    log(f"turns: {[(t['id'], t['type']) for t in changes]}")

    report = {"harness": harness, "judge_harness": judge_harness, "suite": suite_id,
              "task_id": TASK_ID, "run_id": RUN_ID,
              "golden_validated": golden_validated,
              "admission_preflight": admission_preflight,
              "changes": [{key: t.get(key) for key in
                           ("id", "type", "criteria_introduced", "criteria_retired",
                            "state_fields_introduced", "state_fields_retired")}
                          for t in changes],
              "checkpoints": []}
    report_path = OUT / "report.json"

    def save():
        report_path.write_text(json.dumps(report, indent=2, default=str))

    index = ws / "index.html"
    url = f"http://127.0.0.1:{settings.server_port}/sandbox/{TASK_ID}/{RUN_ID}/index.html"
    prev_scores = []          # checkpoint_score dicts of earlier rounds (for stalled detection)

    for k, turn in enumerate(changes):
        cp = k + 1
        ttype = turn["type"]
        contract = render_state_contract(entry, k)

        # ── Prompt assembly (protocol §4.1) ──
        if k == 0:
            turn_text = (entry["text"].rstrip() + "\n\n" + contract
                         + "\n\n## 本轮用户消息\n\n" + turn["message"])
            k_suite = filter_suite_for_turn(suite, changes, k)
            prompt_full = build_prompt_with_assets(k_suite, {**entry, "text": turn_text})
            feedback = prompt_full          # execute_harness takes it raw on attempt 1
        else:
            feedback = contract + "\n\n## 本轮用户消息\n\n" + turn["message"]
            # What the harness actually sees, saved for audit / passed to the judge.
            prompt_full = CHANGE_PROMPTS[ttype].format(feedback=feedback,
                                                       sandbox_path=str(ws.resolve()))
        # Retries of any turn go through continue_harness -> CONTINUE_PROMPT.
        executor_mod.CONTINUE_PROMPT = CHANGE_PROMPTS[ttype]

        rec = {"checkpoint": cp, "turn_id": turn["id"], "turn_type": ttype,
               "prompt_chars": len(prompt_full),
               "active_criteria": [c["id"] for c in active_criteria(entry, k)],
               "new_ids": new_ids(entry, k),
               "regression_ids": regression_ids(entry, k),
               "assets_visible": sorted(visible_assets(changes, k))}
        (OUT / f"cp{cp}_prompt.md").write_text(prompt_full)

        log(f"=== checkpoint {cp}/{len(changes)}: {turn['id']} ({ttype}) — generating ===")
        rec["attempts"] = []
        task_text = feedback
        smoke = None

        for attempt in range(1, retries + 2):
            t0 = time.time()
            if k == 0 and attempt == 1:
                res = await execute_harness(harness, task_text, ws, timeout=gen_timeout,
                                            run_id=f"change_cp{cp}a{attempt}")
            else:
                res = await continue_harness(harness, task_text, ws, timeout=gen_timeout,
                                             run_id=f"change_cp{cp}a{attempt}")
            gen = {key: res.get(key) for key in
                   ("success", "error", "generation_time_ms", "metrics", "files_created")}
            gen["stdout_tail"] = (res.get("stdout_tail") or "")[-1500:]
            gen["stderr_tail"] = (res.get("stderr_tail") or "")[-800:]
            gen["attempt"] = attempt
            gen["artifact_present"] = index.exists()
            gen["infra"] = classify_infra(res.get("stdout_tail"), res.get("stderr_tail"),
                                          res.get("error"))
            rec["attempts"].append(gen)
            log(f"  gen attempt {attempt} in {time.time()-t0:.0f}s success={res.get('success')} "
                f"artifact={gen['artifact_present']} infra={gen['infra']}")

            if not gen["artifact_present"]:
                if attempt <= retries:
                    log(f"  no index.html -> retrying (attempt {attempt+1}/{retries+1})")
                continue

            if not use_smoke:
                break
            smoke = await smoke_check(url)
            gen["smoke"] = smoke
            log(f"  SMOKE alive={smoke['alive']} frames={smoke['frames']} draws={smoke['draw_calls']}")
            if smoke["alive"]:
                break
            for e in (smoke.get("errors", []) + smoke.get("console_errors", []))[:3]:
                log(f"      {str(e).splitlines()[0][:160]}")
            if attempt <= retries:
                task_text = feedback + crash_report(smoke)
                log(f"  DEAD -> feeding stack back (attempt {attempt+1}/{retries+1})")

        rec["smoke"] = smoke
        if not rec["attempts"][-1]["artifact_present"]:
            rec["chain_aborted"] = True
            rec["abort_reason"] = f"no index.html after {retries+1} attempts"
            log(f"  ABORTING: {rec['abort_reason']}")
            report["checkpoints"].append(rec)
            save()
            return

        # ── Git commit + diff metric (protocol §4.4) ──
        rec["index_bytes"] = index.stat().st_size if index.exists() else 0
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", f"cp{cp} {turn['id']}")
        rec["git_sha"] = git("rev-parse", "--short", "HEAD").strip()
        if cp > 1:
            rec["diff_stat"] = git("diff", "--stat", "HEAD~1", "HEAD").strip()
        else:
            rec["diff_stat"] = git("show", "--stat", "--format=", "HEAD").strip()
        log(f"  commit {rec['git_sha']} index={rec['index_bytes']}B\n{rec['diff_stat']}")

        rec["full_rewrite"] = False
        if index.exists():
            shutil.copy2(index, OUT / f"cp{cp}_index.html")
            prev_snap = OUT / f"cp{cp-1}_index.html"
            if cp > 1 and prev_snap.exists():
                # Line-level similarity: char-level SequenceMatcher is quadratic on ~100KB
                # files; for the 0.5 full-rewrite threshold line diff is the same signal.
                sim = difflib.SequenceMatcher(
                    None,
                    prev_snap.read_text(errors="replace").splitlines(),
                    index.read_text(errors="replace").splitlines(),
                ).ratio()
                rec["index_similarity"] = round(sim, 4)
                rec["full_rewrite"] = sim < FULL_REWRITE_THRESHOLD
                if rec["full_rewrite"]:
                    log(f"  FULL REWRITE detected (similarity={rec['index_similarity']})")

        # ── Judge: active criteria + absence checks (protocol §4.3) ──
        criteria_k = active_criteria(entry, k)
        abs_all = absence_assertions(entry, k)
        abs_det = [a for a in abs_all if a.get("mode") == "deterministic"]
        abs_agent = [a for a in abs_all if a.get("mode") == "agent"]
        judge_criteria = criteria_k + [absence_pseudo_criterion(a) for a in abs_agent]

        log(f"=== checkpoint {cp}: judging {len(criteria_k)} active criteria "
            f"+ {len(abs_agent)} agent absence checks; {len(abs_det)} det absence checks ===")
        t0 = time.time()
        try:
            from app.services.deprecated.judge import judge_run

            rows = await judge_run(html_url=url, criteria=judge_criteria, prompt=prompt_full,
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

            # Absence results: deterministic engine + agent pseudo-criteria verdicts.
            abs_results = await _run_det(url, abs_det) if abs_det else []
            for r in rows:
                cid = r.get("criterion_id", "")
                if cid.startswith("absent:") and r.get("evidence_type") != "not_evaluated":
                    abs_results.append({"assertion_id": cid[len("absent:"):],
                                        "verdict": "PASS" if r["passed"] else "FAIL"})
            rec["absence"] = abs_results

            sc = checkpoint_score(rows, rec["new_ids"], rec["regression_ids"], abs_results)
            sc["full_rewrite"] = rec["full_rewrite"]
            rec["score"] = sc
            log(f"  score={sc['score'] and round(sc['score'], 3)} "
                f"new={sc['new']} reg={sc['reg']} rem={sc['rem']}")

            # ── Stalled detection (protocol §4.5): 2 consecutive rounds with
            # new==0 and a net regression drop. Recorded, never aborts the chain.
            rec["stalled"] = False
            if prev_scores:
                prev = prev_scores[-1]
                if (prev.get("new") == 0 and sc.get("new") == 0
                        and prev.get("reg") is not None and sc.get("reg") is not None
                        and sc["reg"] < prev["reg"]):
                    rec["stalled"] = True
                    log("  STALLED: new==0 for 2 rounds and regression dropped")
            prev_scores.append(sc)
        except JudgeUnmeasurable as e:
            rec["judge"] = None
            rec["judge_unmeasurable"] = str(e)
            rec["score"] = None
            rec["stalled"] = False
            prev_scores.append(None)
            log(f"  JUDGE UNMEASURABLE: {e}")

        report["checkpoints"].append(rec)
        save()

    # ── Trajectory (protocol §4 计分): mean per-checkpoint score + final round ──
    traj_input = [{"score": (c.get("score") or {}).get("score") if c.get("score") else None,
                   "stalled": c.get("stalled", False),
                   "full_rewrite": c.get("full_rewrite", False)}
                  for c in report["checkpoints"]]
    report["trajectory"] = trajectory_score(traj_input)
    report["git_log"] = git("log", "--oneline", "--stat").strip()
    save()
    log(f"trajectory={report['trajectory']}")
    log(f"done -> {report_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Historical change-suite whole-run judge experiment.")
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
    ap.add_argument("--strict-admission", action="store_true",
                    help="mutation/flake 产物缺失或过期时硬拦（默认只 WARNING 放行研究性实验）")
    a = ap.parse_args()
    main._force = a.force
    main._strict_admission = a.strict_admission
    asyncio.run(main(a.suite, a.harness, a.gen_timeout, a.judge_timeout,
                     a.judge_harness, a.retries, not a.no_smoke))
