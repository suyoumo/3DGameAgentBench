"""Recover a legacy imported run whose UTF-8 verdict failed to persist on Windows.

Only handles the specific UnicodeDecodeError/empty-results case. Never launches a
Judge, changes raw evidence, overwrites existing judgments, or handles fused suites.
Defaults to a dry run; --apply persists through the canonical score_run function.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from app.config import settings
from app.database import async_session
from app.models import EvalTask, ModelRun, JudgeResult
from app.services.deprecated import judge
from app.services.scoring import score_run


async def recover(db, run_id, apply=False):
    run = await db.get(ModelRun, run_id)
    if not run or run.status != "unmeasurable" or "UnicodeDecodeError" not in (run.error or ""):
        raise ValueError("Only a completed verdict's UnicodeDecodeError can be recovered")
    task = await db.get(EvalTask, run.task_id)
    metrics = dict(run.metrics_json or {})
    if not metrics.get("imported") or task.status != "unmeasurable" or task.suite_id:
        raise ValueError("Only a stopped, imported, non-suite task is supported")
    if any(c.get("assertions") for c in task.criteria_json):
        raise ValueError("Deterministic/fused criteria require their original fusion pipeline")
    if (await db.execute(select(JudgeResult).where(JudgeResult.run_id == run_id))).first():
        raise ValueError("Existing judgments must never be overwritten")
    siblings = (await db.execute(select(ModelRun).where(ModelRun.task_id == task.id))).scalars().all()
    if len(siblings) != 1:
        raise ValueError("Recovery requires a single-run imported task")
    attempts = metrics.get("scoring", {}).get("judge_attempts", 1)
    suffix = "_retry" if attempts > 1 else ""
    directory = settings.sandbox_dir / task.id / f"judge_{run.id}{suffix}"
    if (directory / ".browser_port").exists():
        raise ValueError("Browser is still active")
    path = directory / "verdict.json"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, list) or any(not isinstance(row.get("passed"), bool) for row in raw):
        raise ValueError("Verdict must contain explicit binary judgments")
    outcome, rows = score_run(task.criteria_json, judge._read_verdict_file(path, task.criteria_json))
    if outcome.judged != outcome.declared or outcome.duplicates_dropped or outcome.unknown_ids_dropped:
        raise ValueError("Recovery requires complete, unique, declared criterion judgments")
    scene = json.loads((directory / "scene_info.json").read_text(encoding="utf-8-sig"))
    command = "./bt.cmd" if (directory / "bt.cmd").exists() else "./bt"
    prompt = judge.JUDGE_PROMPT.replace("./bt", command).replace("<<EVIDENCE_BRIEF>>", judge._build_evidence_brief(scene))
    prompt_hash = judge.judge_prompt_hash(prompt)
    harness = judge.get_harness_spec(task.judge_harness)
    model = judge._judge_model_id(harness, task.judge_harness)
    audit = {"verdict_sha256": digest, "previous_error": run.error, "original_scoring": metrics.get("scoring"),
             "method": "UTF-8 parse of the original verdict; canonical score_run; no new Judge call",
             "recovered_at": datetime.now(timezone.utc).isoformat(), "judge_prompt_hash": prompt_hash}
    if apply:
        for row in rows:
            db.add(JudgeResult(run_id=run.id, **row, judge_model=model, judge_prompt_hash=prompt_hash))
        run.status, run.score, run.unmeasurable_reason, run.error = "completed", outcome.score, None, None
        run.metrics_json = {**metrics, "scoring": {**outcome.as_metrics(), "judge_attempts": attempts},
                            "verdict_recovery": audit}
        task.status = "completed"
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Verdict changed during recovery")
        await db.commit()
    return {"run_id": run.id, "applied": apply, **outcome.as_metrics(), "recovery": audit}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    async with async_session() as db:
        print(json.dumps(await recover(db, args.run_id, args.apply), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
