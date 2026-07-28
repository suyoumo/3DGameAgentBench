#!/usr/bin/env python3
"""P0 migration: separate harness failure from model failure, and re-derive every score
through the single scoring path in app/services/scoring.py.

Idempotent. Run from the repo root:  .venv/bin/python scripts/migrate_p0.py [--apply]

Without --apply it only reports what it would change.

What it does
------------
1. Adds `model_runs.unmeasurable_reason`.
2. Deduplicates `judge_results` on (run_id, criterion_id) — first row wins — then adds the
   UNIQUE index that makes the duplication impossible again.
3. Retags filler / infra-failure rows with evidence_type='not_evaluated' so they stop
   counting as failed criteria. Their text is preserved as the audit trail.
4. Re-derives every run's score with `score_run()`. Runs whose "verdict" was really a judge
   auth failure / page-load timeout / unparseable output become status='unmeasurable' with
   score=NULL instead of the 0.0 they were recorded as.
"""

import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.scoring import (  # noqa: E402
    EVIDENCE_NOT_EVALUATED,
    STATUS_UNMEASURABLE,
    JudgeUnmeasurable,
    detect_infra_failure,
    score_run,
)

DB = ROOT / "data" / "arena.db"

# Filler evidence_text written by the old all-FAIL error paths. These rows are not judgments.
# Each maps to the JudgeUnmeasurable kind the current code would raise for the same cause.
FILLER_KINDS = {
    "Judge produced no parseable verdict": "no_verdict",
    "Not evaluated": "no_verdict",
    "Judge returned no verdict": "no_verdict",
    "Judge agent timed out": "timeout",
    "Cancelled": "cancelled",
    "Page load failed": "page_load",
    "Binary ": "binary_missing",
}
FILLER_PREFIXES = tuple(FILLER_KINDS)


def _is_filler(evidence_text: str | None, evidence_type: str | None) -> bool:
    if evidence_type == EVIDENCE_NOT_EVALUATED:
        return True
    t = (evidence_text or "").strip()
    return bool(t) and t.startswith(FILLER_PREFIXES)


def _filler_kind(evidence_text: str | None) -> str | None:
    t = (evidence_text or "").strip()
    for prefix, kind in FILLER_KINDS.items():
        if t.startswith(prefix):
            return kind
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    args = ap.parse_args()

    if not DB.exists():
        print(f"no database at {DB}")
        return 1

    if args.apply:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup = DB.with_suffix(f".db.bak-p0-{stamp}")
        shutil.copy2(DB, backup)
        print(f"backup → {backup.name}")

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    # ── 1. schema: unmeasurable_reason ──
    cols = {r[1] for r in cur.execute("PRAGMA table_info(model_runs)")}
    if "unmeasurable_reason" not in cols:
        print("+ ALTER TABLE model_runs ADD COLUMN unmeasurable_reason VARCHAR(40)")
        if args.apply:
            cur.execute("ALTER TABLE model_runs ADD COLUMN unmeasurable_reason VARCHAR(40)")
    else:
        print("= model_runs.unmeasurable_reason already present")

    # ── 2. dedupe + UNIQUE(run_id, criterion_id) ──
    dups = list(cur.execute("""
        SELECT run_id, criterion_id, COUNT(*) n FROM judge_results
        GROUP BY run_id, criterion_id HAVING n > 1
    """))
    dropped = 0
    for d in dups:
        keep = cur.execute(
            "SELECT id FROM judge_results WHERE run_id=? AND criterion_id=? ORDER BY rowid LIMIT 1",
            (d["run_id"], d["criterion_id"]),
        ).fetchone()["id"]
        victims = [r["id"] for r in cur.execute(
            "SELECT id FROM judge_results WHERE run_id=? AND criterion_id=? AND id!=?",
            (d["run_id"], d["criterion_id"], keep))]
        dropped += len(victims)
        if args.apply:
            cur.executemany("DELETE FROM judge_results WHERE id=?", [(v,) for v in victims])
    print(f"{'+' if dropped else '='} duplicate judge_results rows dropped: {dropped}")

    idx = {r["name"] for r in cur.execute("PRAGMA index_list(judge_results)")}
    if "uq_judge_run_criterion" not in idx:
        print("+ CREATE UNIQUE INDEX uq_judge_run_criterion ON judge_results(run_id, criterion_id)")
        if args.apply:
            cur.execute("CREATE UNIQUE INDEX uq_judge_run_criterion "
                        "ON judge_results(run_id, criterion_id)")
    else:
        print("= uq_judge_run_criterion already present")

    # ── 3. retag filler rows ──
    retag = [r["id"] for r in cur.execute(
        "SELECT id, evidence_text, evidence_type FROM judge_results")
        if _is_filler(r["evidence_text"], r["evidence_type"]) and r["evidence_type"] != EVIDENCE_NOT_EVALUATED]
    print(f"{'+' if retag else '='} rows retagged evidence_type='{EVIDENCE_NOT_EVALUATED}': {len(retag)}")
    if args.apply and retag:
        cur.executemany("UPDATE judge_results SET evidence_type=?, failure_category=NULL WHERE id=?",
                        [(EVIDENCE_NOT_EVALUATED, i) for i in retag])
    if args.apply:
        con.commit()

    # ── 4. re-derive every score ──
    runs = list(cur.execute("""
        SELECT m.id, m.status, m.score, m.error, m.metrics_json, t.suite_id, t.criteria_json
        FROM model_runs m JOIN eval_tasks t ON t.id = m.task_id
        WHERE m.status IN ('completed', 'unmeasurable')
    """))
    changed, unmeasurable, unchanged = [], [], 0

    for run in runs:
        criteria = json.loads(run["criteria_json"]) if run["criteria_json"] else []
        rows = [dict(r) for r in cur.execute(
            "SELECT criterion_id, passed, confidence, evidence_type, evidence_text, judge_reasoning "
            "FROM judge_results WHERE run_id=?", (run["id"],))]
        filler_kinds = []
        for r in rows:
            r["passed"] = bool(r["passed"])
            # Mirror step 3 in memory so a dry run reports exactly what --apply would do.
            if _is_filler(r["evidence_text"], r["evidence_type"]):
                kind = _filler_kind(r["evidence_text"])
                if kind:
                    filler_kinds.append(kind)
                r["evidence_type"] = EVIDENCE_NOT_EVALUATED

        # Was this "verdict" actually the judge harness failing? Only scan the filler rows and
        # the run error — a real per-criterion judgment proves the judge WAS working, and its
        # reasoning text ("line 429", "status 401") must never be read as an infra signal.
        text = " ".join(
            f"{r['judge_reasoning'] or ''} {r['evidence_text'] or ''}"
            for r in rows if r["evidence_type"] != "agent_judgment"
        )
        text += " " + (run["error"] or "")
        infra = detect_infra_failure(text)
        if not infra and filler_kinds:
            # No auth/quota/service signal, but the rows themselves were error placeholders.
            # Prefer the most specific cause present.
            for kind in ("page_load", "timeout", "binary_missing", "cancelled", "no_verdict"):
                if kind in filler_kinds:
                    infra = (kind, f"legacy all-FAIL rows written by the {kind} error path")
                    break

        try:
            if infra:
                raise JudgeUnmeasurable(infra[0], infra[1])
            outcome, _ = score_run(criteria, rows)
        except JudgeUnmeasurable as exc:
            unmeasurable.append((run["suite_id"], run["score"], exc.kind, exc.detail[:80]))
            if args.apply:
                metrics = json.loads(run["metrics_json"]) if run["metrics_json"] else {}
                metrics["scoring"] = {"status": STATUS_UNMEASURABLE, "reason": exc.kind,
                                      "detail": exc.detail[:500], "migrated": "p0"}
                err = (run["error"] or "")
                tag = f"\n[unmeasurable:{exc.kind}] {exc.detail[:300]}"
                cur.execute(
                    "UPDATE model_runs SET status=?, score=NULL, unmeasurable_reason=?, "
                    "metrics_json=?, error=? WHERE id=?",
                    (STATUS_UNMEASURABLE, exc.kind, json.dumps(metrics),
                     (err + tag).strip() if tag not in err else err, run["id"]))
            continue

        old = run["score"]
        if old is None or abs(old - outcome.score) > 1e-9 or run["status"] != "completed":
            changed.append((run["suite_id"], old, round(outcome.score, 4),
                            f"{outcome.passed}/{outcome.judged} of {outcome.declared}"))
            if args.apply:
                metrics = json.loads(run["metrics_json"]) if run["metrics_json"] else {}
                metrics["scoring"] = {**outcome.as_metrics(), "migrated": "p0"}
                cur.execute("UPDATE model_runs SET status='completed', score=?, "
                            "unmeasurable_reason=NULL, metrics_json=? WHERE id=?",
                            (outcome.score, json.dumps(metrics), run["id"]))
        else:
            unchanged += 1
            if args.apply:
                metrics = json.loads(run["metrics_json"]) if run["metrics_json"] else {}
                metrics["scoring"] = {**outcome.as_metrics(), "migrated": "p0"}
                cur.execute("UPDATE model_runs SET metrics_json=? WHERE id=?",
                            (json.dumps(metrics), run["id"]))

    if args.apply:
        con.commit()

    print(f"\n── scores re-derived ({len(runs)} runs examined) ──")
    print(f"unchanged: {unchanged}")
    print(f"\nnow unmeasurable ({len(unmeasurable)}) — these were NOT model failures:")
    for suite, old, kind, detail in sorted(unmeasurable):
        print(f"  {suite:26s} score {str(old):>5s} → NULL   [{kind}] {detail}")
    print(f"\nscore changed ({len(changed)}):")
    for suite, old, new, frac in sorted(changed):
        print(f"  {suite:26s} {str(old):>5s} → {new:<6} ({frac})")

    con.close()
    if not args.apply:
        print("\nDRY RUN — re-run with --apply to write.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
