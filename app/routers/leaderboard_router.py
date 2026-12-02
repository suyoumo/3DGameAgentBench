"""Leaderboard aggregation.

The ranking rule this module enforces (P0-2): **a mean over different suites is not a
comparison.** The previous version averaged each harness's scores over whatever suites it
happened to run and sorted the result. In the current database 5 of the 6 harness pairs
share *zero* suites and the sixth shares 3, so that sort was ordering harnesses by which
questions they drew, not by how good they are.

So the payload now separates three different things:

* ``harnesses``  — per-harness descriptive stats. Honest about what they are: a summary of
  that harness's own run set, NOT a rank. Each row carries the suites it covers.
* ``ranking``    — the only apples-to-apples number. Computed over the intersection of
  suites that every harness in the group actually ran, and omitted entirely when no group
  shares at least ``MIN_SHARED`` items.
* ``pairwise``   — paired comparison for every harness pair over their shared suites,
  with ``n_shared`` always visible so a 3-suite "win" can't be read as a verdict.

``by_tier`` stratifies by ``difficulty_tier`` from suite.json, because an easy-suite mean
and an expert-suite mean are not the same quantity either. Only 21 of 81 suites declare a
tier today; the rest report as ``unrated`` rather than being silently folded in.
"""

from __future__ import annotations

import itertools
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import EvalTask, JudgeResult, ModelRun
from app.services.score_statistics import FORMAL_RANKING_MIN_COVERAGE, scene_ranking_eligibility
from app.services.scoring import (
    EVIDENCE_NOT_EVALUATED,
    STATUS_COMPLETED,
    STATUS_UNMEASURABLE,
)
from app.services.suite_runner import get_suite

router = APIRouter(prefix="/api", tags=["leaderboard"])

# Below this many shared suites a paired mean is noise. Reported, but never ranked.
MIN_SHARED = 5
# Guard on the subset search below; harnesses beyond this are trimmed to the most-run ones.
MAX_GROUP_SEARCH = 12

TIER_ORDER = ["easy", "medium", "hard", "expert", "unrated"]

# Visual-floor tiers (app/services/visual_floor.py). Counted per harness for display,
# never averaged into any score.
VISUAL_FLOOR_TIERS = ("anchor-class", "normal", "sub-floor")

_tier_cache: dict[str, str] = {}


def _gen_variant_key(model: str, config: dict) -> str:
    """Stable identity for model + generation sampling config (excluding post-judging identity)."""
    if not config:
        return model
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"{model}~gen:{hashlib.sha1(canonical.encode('utf-8')).hexdigest()[:10]}"


def _run_variant(run: ModelRun) -> tuple[str, str, dict]:
    """Keep sampling and scoring-identity variants separate without changing the executable harness id.

    IMPORTANT: Bind ``base_judge_prompt_sha256`` (the fixed judge template hash), NEVER the
    per-run ``judge_prompt_hash`` (which embeds per-game source/plan/runtime and would shard
    every scene_harness run into a 1-task singleton bucket).
    """
    metrics = run.metrics_json or {}
    stored = (metrics.get("generation_config") or {})
    config = {
        key: stored[key]
        for key in ("max_tokens", "temperature")
        if stored.get(key) is not None
    }
    eval_identity: dict[str, object] = {}
    scoring = metrics.get("scoring") or {}
    scene_ev = metrics.get("scene_evidence") or {}
    eval_sha = (
        metrics.get("evaluator_sha256")
        or scoring.get("evaluator_sha256")
        or scene_ev.get("evaluator_sha256")
        or metrics.get("evaluator_code_sha256")
        or scoring.get("evaluator_code_sha256")
        or scene_ev.get("evaluator_code_sha256")
    )
    if isinstance(eval_sha, str) and eval_sha.strip():
        eval_identity["evaluator_sha256"] = eval_sha.strip()
    eval_policy = (
        metrics.get("evaluation_policy")
        or scoring.get("evaluation_policy")
        or scene_ev.get("evaluation_policy")
    )
    if eval_policy is not None:
        eval_identity["evaluation_policy"] = eval_policy
    judge_harness = (
        metrics.get("judge_harness")
        or scoring.get("judge_harness")
        or scene_ev.get("judge_harness")
    )
    if isinstance(judge_harness, str) and judge_harness.strip():
        eval_identity["judge_harness"] = judge_harness.strip()
    judge_model = (
        metrics.get("judge_model")
        or scoring.get("judge_model")
        or scene_ev.get("judge_model")
    )
    if isinstance(judge_model, str) and judge_model.strip():
        eval_identity["judge_model"] = judge_model.strip()
    base_prompt_hash = (
        metrics.get("base_judge_prompt_sha256")
        or scoring.get("base_judge_prompt_sha256")
        or scene_ev.get("base_judge_prompt_sha256")
    )
    if isinstance(base_prompt_hash, str) and base_prompt_hash.strip():
        eval_identity["base_judge_prompt_sha256"] = base_prompt_hash.strip()
    reasoning_effort = (
        metrics.get("reasoning_effort")
        or scoring.get("reasoning_effort")
        or scene_ev.get("reasoning_effort")
    )
    if isinstance(reasoning_effort, str) and reasoning_effort.strip():
        eval_identity["reasoning_effort"] = reasoning_effort.strip()
    transport = (
        metrics.get("judge_transport")
        or scoring.get("judge_transport")
        or scene_ev.get("judge_transport")
    )
    if transport is not None:
        eval_identity["judge_transport"] = transport
    grading_policy = (
        metrics.get("grading_policy")
        or scoring.get("grading_policy")
        or scene_ev.get("grading_policy")
    )
    if isinstance(grading_policy, str) and grading_policy.strip():
        eval_identity["grading_policy"] = grading_policy.strip()

    if not config and not eval_identity:
        return run.model, run.display_name, {}
    identity_payload: dict[str, object] = {}
    if config:
        identity_payload.update(config)
    if eval_identity:
        identity_payload["eval_identity"] = eval_identity
    canonical = json.dumps(identity_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:10]
    detail_parts = [f"{key}={value}" for key, value in config.items()]
    if eval_identity:
        if "judge_harness" in eval_identity:
            detail_parts.append(f"judge={eval_identity['judge_harness']}")
        if "evaluator_sha256" in eval_identity:
            detail_parts.append(f"eval={str(eval_identity['evaluator_sha256'])[:8]}")
        if "evaluation_policy" in eval_identity:
            pol = eval_identity["evaluation_policy"]
            pol_name = pol.get("name") if isinstance(pol, dict) else str(pol)
            if pol_name:
                detail_parts.append(f"policy={pol_name}")
    details = ", ".join(detail_parts)
    display = f"{run.display_name} [{details}]" if details else run.display_name
    return f"{run.model}~{digest}", display, config


def _tier_of(suite_id: str | None) -> str:
    """difficulty_tier from suite.json, or 'unrated'. Cached — this is a hot path."""
    if not suite_id:
        return "unrated"
    if suite_id not in _tier_cache:
        suite = get_suite(suite_id) or {}
        tier = str(suite.get("difficulty_tier") or "").strip().lower()
        _tier_cache[suite_id] = tier if tier in TIER_ORDER else "unrated"
    return _tier_cache[suite_id]


_taxonomy_cache: dict[str, dict | None] = {}

# Canonical admission verdicts (probe_longhorizon/suite_admission.py). Read fresh on
# every request — statuses move while offline sweeps run, and the files are tiny.
_ADMISSION_DIR = Path(__file__).parent.parent.parent / "probe_longhorizon" / "artifacts" / "admission"


def _admission_of(suite_id: str | None) -> str:
    if not suite_id:
        return "not_evaluated"
    path = _ADMISSION_DIR / suite_id / "verdict.json"
    if not path.exists():
        return "not_evaluated"
    try:
        return json.loads(path.read_text()).get("status") or "not_evaluated"
    except Exception:
        return "not_evaluated"


def _taxonomy_of(suite_id: str | None) -> dict | None:
    """taxonomy block from suite.json, or None for pre-taxonomy (legacy) suites.
    Cached — same hot path as _tier_of."""
    if not suite_id:
        return None
    if suite_id not in _taxonomy_cache:
        suite = get_suite(suite_id) or {}
        tax = suite.get("taxonomy")
        _taxonomy_cache[suite_id] = tax if isinstance(tax, dict) else None
    return _taxonomy_cache[suite_id]


def _in_board(suite_id: str | None, board: str) -> bool:
    """Board membership for a task's suite.

    * ``change`` — suite.json carries a taxonomy block with a new-family role
      (task / protocol_sample / exemplar / migrated-change-suite).
    * ``legacy`` — a real suite with no taxonomy block, OR a legacy suite carrying a
      triage role (``seed`` = retired seed library, ``retrofit`` = awaiting rebuild as
      a change suite). Triage blocks are metadata stamps, not a change of generation.
    * ``all``    — both of the above plus suite-less ad-hoc tasks (which belong to no
      split board: they are not suites at all).

    A taxonomy role of ``deprecated`` is excluded from every board, including ``all``.
    """
    tax = _taxonomy_of(suite_id)
    role = tax.get("role") if tax is not None else None
    if role == "deprecated":
        return False
    if board == "all":
        return True
    if suite_id is None:
        return False
    if role in ("seed", "retrofit"):
        return board == "legacy"
    return (board == "change") == (tax is not None)


def _item_content_digest(task: EvalTask) -> str | None:
    """Short stable content digest of a task's rubric/specification (or prompt when criteria are absent)
    so different rubric/prompt versions sharing the same suite_id/prompt_id are never paired."""
    spec = getattr(task, "rubric_specification_json", None)
    criteria = getattr(task, "criteria_json", None)
    prompt = getattr(task, "prompt", None)
    payload: dict[str, object] = {}
    if spec is not None:
        payload["rubric_specification"] = spec
    if criteria is not None:
        if isinstance(criteria, list) and all(isinstance(c, dict) for c in criteria):
            payload["criteria"] = sorted(
                criteria,
                key=lambda c: (str(c.get("id") or ""), json.dumps(c, sort_keys=True, ensure_ascii=False)),
            )
        else:
            payload["criteria"] = criteria
    if not payload and isinstance(prompt, str) and prompt.strip():
        payload["prompt"] = " ".join(prompt.split())
    if not payload:
        return None
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:10]


def _item_key(task: EvalTask) -> str:
    """The unit of comparison: one prompt of one suite bound to its rubric content version.

    Every task in this database holds exactly one run (one harness), so pairing has to
    happen on the suite/prompt + rubric content identity, not on task_id alone.
    """
    if task.suite_id:
        base = f"{task.suite_id}/{task.prompt_id}" if task.prompt_id else task.suite_id
        digest = _item_content_digest(task)
        return f"{base}@{digest}" if digest else base
    return f"task:{task.id}"


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _best_group(items_by_harness: dict[str, set[str]], min_shared: int):
    """Largest set of harnesses that all ran at least `min_shared` of the same items.

    Prefers more harnesses first, then more shared items. Returns (harness_ids, shared)
    or None when nothing qualifies. Prunes harnesses without at least one qualifying
    peer BEFORE truncating to MAX_GROUP_SEARCH so disjoint high-count harnesses cannot
    crowd out a valid shared comparison group.
    """
    all_hids = list(items_by_harness)
    eligible_hids = [
        h for h in all_hids
        if any(
            other != h and len(items_by_harness[h] & items_by_harness[other]) >= min_shared
            for other in all_hids
        )
    ]
    if len(eligible_hids) < 2:
        return None
    hids = sorted(eligible_hids, key=lambda h: (-len(items_by_harness[h]), h))
    hids = hids[:MAX_GROUP_SEARCH]
    for size in range(len(hids), 1, -1):
        best = None
        for combo in itertools.combinations(hids, size):
            shared = set.intersection(*(items_by_harness[h] for h in combo))
            if len(shared) >= min_shared and (best is None or len(shared) > len(best[1])):
                best = (list(combo), shared)
        if best:
            return best
    return None


@router.get("/leaderboard")
async def get_leaderboard(
    board: Literal["all", "change", "legacy"] = "all",
    scoring_protocol: Literal["scene_harness", "legacy", "all"] = "scene_harness",
    db: AsyncSession = Depends(get_db),
):
    """Per-harness stats, a paired ranking when one is possible, and tier strata.

    Runs with ``score IS NULL`` never enter any mean: a run the judge could not measure
    (``status='unmeasurable'``) is a harness failure, not a 0.0 the model earned. Those
    are surfaced as ``unmeasurable_count`` instead.

    ``board`` scopes every number in the payload to one suite generation:
    ``change`` = suites whose suite.json has a taxonomy block, ``legacy`` = suites
    without one, ``all`` (default) = both. Suites with taxonomy role ``deprecated``
    are excluded from every board.

    ``scoring_protocol`` physically isolates incompatible scoring contracts (PR #208 §3.3):
    ``scene_harness`` (default) admits only formal scene_harness runs meeting the unified
    Enhanced Plan B gate (coverage >= 0.80, interval-disclosed conservative lower bound);
    ``legacy`` isolates historical legacy/checkpoint runs for read-only inspection;
    ``all`` is diagnostic-only and emits a mixing warning.
    """
    run_rows = (await db.execute(
        select(ModelRun, EvalTask).join(EvalTask, EvalTask.id == ModelRun.task_id)
    )).all()

    # criteria pass counts, excluding rows the judge never actually returned a verdict for
    judged: dict[str, tuple[int, int]] = {}
    rows = (await db.execute(
        select(
            JudgeResult.run_id,
            func.sum(case((JudgeResult.passed.is_(True), 1), else_=0)),
            func.count(),
        )
        .where(JudgeResult.evidence_type.not_in(
            [EVIDENCE_NOT_EVALUATED, "undiscover", "spec_unavailable", "adapter_withheld"]))
        .group_by(JudgeResult.run_id)
    )).all()
    for run_id, passed_count, judged_count in rows:
        judged[run_id] = (passed_count or 0, judged_count)

    stats: dict[str, dict] = {}
    # harness -> item_key -> [scores]   (a repeat of the same item is averaged, not double-counted)
    matrix: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    bounds_matrix: dict[str, dict[str, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    unknown_ratio_matrix: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    exact_matrix: dict[str, dict[str, list[bool]]] = defaultdict(lambda: defaultdict(list))
    tier_item_scores: dict[str, dict[str, dict[str, list[float]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    failed_items_by_hid: dict[str, set[str]] = defaultdict(set)
    gen_key_to_hids: dict[str, set[str]] = defaultdict(set)
    # Generation failures/cancellations without post-judging eval_identity are queued by gen_key
    # so they can be attributed back to their model's scored cohort(s) instead of orphaned.
    pending_gen_outcomes: dict[str, list[tuple[str, str]]] = defaultdict(list)
    items_seen: set[str] = set()
    excluded_protocol_runs = 0
    below_coverage_runs = 0

    for run, task in run_rows:
        if not _in_board(task.suite_id, board):
            continue
        metrics = run.metrics_json or {}
        is_scene = bool(metrics.get("scoring_mode") == "scene_harness" or metrics.get("scene_evidence"))
        if scoring_protocol == "scene_harness" and not is_scene:
            excluded_protocol_runs += 1
            continue
        if scoring_protocol == "legacy" and is_scene:
            excluded_protocol_runs += 1
            continue
        hid, variant_name, generation_config = _run_variant(run)
        gen_key = _gen_variant_key(run.model, generation_config)
        has_eval_identity = (hid != run.model and hid != gen_key and (
            metrics.get("evaluator_sha256") or metrics.get("evaluator_code_sha256")
            or (metrics.get("scoring") or {}).get("evaluator_sha256")
            or (metrics.get("scene_evidence") or {}).get("evaluator_sha256")
            or (metrics.get("scene_evidence") or {}).get("evaluator_code_sha256")
            or metrics.get("evaluation_policy") or (metrics.get("scoring") or {}).get("evaluation_policy")
            or (metrics.get("scene_evidence") or {}).get("evaluation_policy")
            or metrics.get("judge_harness") or (metrics.get("scoring") or {}).get("judge_harness")
            or (metrics.get("scene_evidence") or {}).get("judge_harness")
            or metrics.get("judge_model") or (metrics.get("scoring") or {}).get("judge_model")
            or (metrics.get("scene_evidence") or {}).get("judge_model")
            or metrics.get("base_judge_prompt_sha256") or (metrics.get("scene_evidence") or {}).get("base_judge_prompt_sha256")
            or metrics.get("reasoning_effort") or (metrics.get("scene_evidence") or {}).get("reasoning_effort")
            or metrics.get("judge_transport") or (metrics.get("scene_evidence") or {}).get("judge_transport")
            or metrics.get("grading_policy") or (metrics.get("scoring") or {}).get("grading_policy")
        ))
        item_key = _item_key(task)
        if run.status in {"failed", "cancelled"} and not has_eval_identity:
            pending_gen_outcomes[gen_key].append((run.status, item_key))
            # Still ensure an entry exists in case this model has zero scored variants
            stats.setdefault(hid, {
                "harness_id": hid,
                "display_name": variant_name,
                "generation_config": generation_config,
                "gen_key": gen_key,
                "has_eval_identity": False,
                "scores": [],
                "score_lowers": [],
                "score_uppers": [],
                "unknown_weight_ratios": [],
                "exact_count": 0,
                "times_ms": [],
                "criteria_passed": 0,
                "criteria_judged": 0,
                "unmeasurable_count": 0,
                "unmeasurable_reasons": defaultdict(int),
                "failed_count": 0,
                "cancelled_count": 0,
                "unjudged_count": 0,
                "repeat_unverified_count": 0,
                "diagnostic_count": 0,
                "below_coverage_count": 0,
                "suite_ids": set(),
                "visual_floor": defaultdict(int),
            })
            continue
        s = stats.setdefault(hid, {
            "harness_id": hid,
            "display_name": variant_name,
            "generation_config": generation_config,
            "gen_key": gen_key,
            "has_eval_identity": bool(has_eval_identity),
            "scores": [],
            "score_lowers": [],
            "score_uppers": [],
            "unknown_weight_ratios": [],
            "exact_count": 0,
            "times_ms": [],
            "criteria_passed": 0,
            "criteria_judged": 0,
            "unmeasurable_count": 0,
            "unmeasurable_reasons": defaultdict(int),
            "failed_count": 0,
            "cancelled_count": 0,
            "unjudged_count": 0,
            "repeat_unverified_count": 0,
            "diagnostic_count": 0,
            "below_coverage_count": 0,
            "suite_ids": set(),
            "visual_floor": defaultdict(int),
        })
        gen_key_to_hids[gen_key].add(hid)

        # Visual-floor tier counts: an advisory axis over every run carrying the
        # evidence, whatever its scoring status. Never enters any mean.
        vf = metrics.get("visual_floor")
        if isinstance(vf, dict) and vf.get("tier") in VISUAL_FLOOR_TIERS:
            s["visual_floor"][vf["tier"]] += 1

        if run.status == STATUS_UNMEASURABLE or run.unmeasurable_reason:
            s["unmeasurable_count"] += 1
            s["unmeasurable_reasons"][run.unmeasurable_reason or "unknown"] += 1
            continue
        if run.status == STATUS_COMPLETED and run.score is None:
            # Generated fine, judging hasn't happened (or is in flight). Not a failure of
            # anything — just not a data point yet.
            s["unjudged_count"] += 1
            continue
        if run.status == "cancelled":
            # Abandoned mid-generation (process killed / orchestrator restart). Neither the model's
            # failure nor a judging failure — counted so it stays visible, never folded into a mean.
            s["cancelled_count"] += 1
            continue
        if run.status == "failed":
            # A model failure (generation errored or timed out), so it belongs in the denominator
            # as a count — but never in a mean, even on the 3 runs that DO carry a score.
            s["failed_count"] += 1
            failed_items_by_hid[hid].add(item_key)
            continue
        if run.status != STATUS_COMPLETED or run.score is None:
            continue

        run_score = float(run.score)
        run_lower = run_score
        run_upper = run_score
        run_unknown_ratio = 0.0
        run_exact = True
        if is_scene:
            scoring = metrics.get("scoring") or {}
            eligible, reject_reason, bounds_info = scene_ranking_eligibility(scoring)
            if not eligible:
                if reject_reason == "below_formal_coverage_threshold":
                    s["below_coverage_count"] += 1
                    s["diagnostic_count"] += 1
                    below_coverage_runs += 1
                else:
                    s["unjudged_count"] += 1
                continue
            evidence = metrics.get("scene_evidence") or {}
            if not (scoring.get("repeatability_verified") is True
                    and evidence.get("repeatability_verified") is True
                    and type(evidence.get("independent_judgments")) is int
                    and evidence["independent_judgments"] >= 2):
                s["repeat_unverified_count"] += 1
                continue
            if not (scoring.get("formal_ranking") is True
                    and evidence.get("formal_ranking") is True):
                s["diagnostic_count"] += 1
                continue
            if isinstance(bounds_info.get("score_lower"), (int, float)):
                run_lower = float(bounds_info["score_lower"])
            if isinstance(bounds_info.get("score_upper"), (int, float)):
                run_upper = float(bounds_info["score_upper"])
            # Fail closed on contradictory run.score outside [score_lower, score_upper];
            # otherwise anchor the point score to the conservative Enhanced Plan B lower bound.
            if not (run_lower - 1e-6 <= run_score <= run_upper + 1e-6):
                s["unjudged_count"] += 1
                continue
            run_score = run_lower
            run_unknown_ratio = float(bounds_info.get("unknown_weight_ratio", 0.0))
            run_exact = bool(bounds_info.get("score_exact", True))

        items_seen.add(item_key)
        matrix[hid][item_key].append(run_score)
        bounds_matrix[hid][item_key].append((run_lower, run_upper))
        unknown_ratio_matrix[hid][item_key].append(run_unknown_ratio)
        exact_matrix[hid][item_key].append(run_exact)
        tier_item_scores[hid][_tier_of(task.suite_id)][item_key].append(run_score)
        s["scores"].append(run_score)
        s["score_lowers"].append(run_lower)
        s["score_uppers"].append(run_upper)
        s["unknown_weight_ratios"].append(run_unknown_ratio)
        if run_exact:
            s["exact_count"] += 1
        s["times_ms"].append(run.generation_time_ms or 0)
        if task.suite_id:
            s["suite_ids"].add(task.suite_id)
        p, n = judged.get(run.id, (0, 0))
        s["criteria_passed"] += p
        s["criteria_judged"] += n

    # Re-attach pre-judging generation failures/cancellations to their model's active scored cohort(s)
    # so evaluation identity suffixes never hide generation failures in an orphan 0-score bucket.
    for gen_key, outcomes in pending_gen_outcomes.items():
        scored_targets = [
            h for h in gen_key_to_hids.get(gen_key, set())
            if matrix.get(h)
        ]
        if scored_targets:
            for target_hid in scored_targets:
                for st, ik in outcomes:
                    if st == "failed":
                        stats[target_hid]["failed_count"] += 1
                        failed_items_by_hid[target_hid].add(ik)
                    elif st == "cancelled":
                        stats[target_hid]["cancelled_count"] += 1
            # Remove empty orphan bucket(s) that only held these unjudged failures
            for orphan_hid in [
                h for h, st_row in list(stats.items())
                if st_row.get("gen_key") == gen_key
                and not st_row.get("has_eval_identity")
                and not matrix.get(h)
                and st_row["unmeasurable_count"] == 0
                and st_row["unjudged_count"] == 0
                and st_row["diagnostic_count"] == 0
                and st_row["repeat_unverified_count"] == 0
            ]:
                stats.pop(orphan_hid, None)
        else:
            # No scored variant for this model/config: keep failures on the base bucket
            base_hids = [
                h for h, st_row in stats.items()
                if st_row.get("gen_key") == gen_key and not st_row.get("has_eval_identity")
            ]
            for base_hid in base_hids:
                for st, ik in outcomes:
                    if st == "failed":
                        stats[base_hid]["failed_count"] += 1
                        failed_items_by_hid[base_hid].add(ik)
                    elif st == "cancelled":
                        stats[base_hid]["cancelled_count"] += 1

    items_by_harness = {h: set(m) for h, m in matrix.items() if m}

    harnesses = []
    for hid, s in stats.items():
        # Deduplicate repeats by item_key so repeating one easy item cannot inflate averages or completion_rate.
        item_keys = sorted(matrix.get(hid, {}))
        n_items = len(item_keys)
        item_scores = [_mean(matrix[hid][k]) for k in item_keys]
        item_lowers = [_mean([pair[0] for pair in bounds_matrix[hid][k]]) for k in item_keys]
        item_uppers = [_mean([pair[1] for pair in bounds_matrix[hid][k]]) for k in item_keys]
        item_unknowns = [_mean(unknown_ratio_matrix[hid][k]) for k in item_keys]
        all_items_exact = bool(n_items) and all(all(exact_matrix[hid][k]) for k in item_keys)

        failed_n = s["failed_count"]
        attempted = n_items + failed_n
        completion_rate = round(n_items / attempted, 3) if attempted else None
        avg_score = round(_mean(item_scores), 3) if n_items else None
        adjusted_score = round(_mean(item_scores) * (n_items / attempted), 3) if (n_items and attempted) else None
        harnesses.append({
            "harness_id": hid,
            "display_name": s["display_name"],
            "generation_config": s["generation_config"],
            "avg_score": avg_score,
            "completion_rate": completion_rate,
            "adjusted_score": adjusted_score,
            "score_lower": round(_mean(item_lowers), 3) if n_items else None,
            "score_upper": round(_mean(item_uppers), 3) if n_items else None,
            "unknown_weight_ratio": round(_mean(item_unknowns), 3) if n_items else None,
            "score_exact": all_items_exact if n_items else None,
            "task_count": n_items,
            "suite_count": len(s["suite_ids"]),
            "criteria_passed": s["criteria_passed"],
            # denominator = criteria with a real verdict, not len(criteria_json)
            "criteria_total": s["criteria_judged"],
            "pass_rate": round(s["criteria_passed"] / s["criteria_judged"], 3) if s["criteria_judged"] else None,
            "avg_time_s": round(_mean(s["times_ms"]) / 1000, 1) if s["times_ms"] else None,
            "unmeasurable_count": s["unmeasurable_count"],
            "unmeasurable_reasons": dict(s["unmeasurable_reasons"]),
            "failed_count": failed_n,
            "cancelled_count": s["cancelled_count"],
            "unjudged_count": s["unjudged_count"],
            "repeat_unverified_count": s["repeat_unverified_count"],
            "diagnostic_count": s["diagnostic_count"],
            "below_coverage_count": s["below_coverage_count"],
            "by_tier": {
                tier: {
                    "n": len(by_item),
                    "mean": round(_mean([_mean(vals) for vals in by_item.values()]), 3),
                }
                for tier, by_item in sorted(tier_item_scores[hid].items(), key=lambda kv: TIER_ORDER.index(kv[0]))
            },
            "visual_floor": {t: s["visual_floor"].get(t, 0) for t in VISUAL_FLOOR_TIERS},
            "suites": sorted(s["suite_ids"]),
        })
    # Harnesses with no scored run at all sort last — they have no mean, not a mean of 0.
    harnesses.sort(key=lambda x: (x["avg_score"] is not None, x["avg_score"] or 0), reverse=True)

    # ── pairwise paired comparison over shared items only ──
    pairwise = []
    for a, b in itertools.combinations(sorted(items_by_harness), 2):
        shared = sorted(items_by_harness[a] & items_by_harness[b])
        name = {h["harness_id"]: h["display_name"] for h in harnesses}
        wins = losses = ties = 0
        ma, mb = [], []
        la, ua, lb, ub = [], [], [], []
        for key in shared:
            sa, sb = _mean(matrix[a][key]), _mean(matrix[b][key])
            ma.append(sa)
            mb.append(sb)
            la.append(_mean([pair[0] for pair in bounds_matrix[a][key]]))
            ua.append(_mean([pair[1] for pair in bounds_matrix[a][key]]))
            lb.append(_mean([pair[0] for pair in bounds_matrix[b][key]]))
            ub.append(_mean([pair[1] for pair in bounds_matrix[b][key]]))
            if sa > sb + 1e-9:
                wins += 1
            elif sb > sa + 1e-9:
                losses += 1
            else:
                ties += 1
        mean_la, mean_ua = (_mean(la), _mean(ua)) if la else (None, None)
        mean_lb, mean_ub = (_mean(lb), _mean(ub)) if lb else (None, None)
        intervals_overlap = (
            bool(mean_la <= mean_ub + 1e-9 and mean_lb <= mean_ua + 1e-9)
            if (mean_la is not None and mean_lb is not None) else None
        )
        pairwise.append({
            "a": a, "b": b,
            "a_name": name.get(a, a), "b_name": name.get(b, b),
            "n_shared": len(shared),
            "mean_a": round(_mean(ma), 3) if ma else None,
            "mean_b": round(_mean(mb), 3) if mb else None,
            "bounds_a": [round(mean_la, 3), round(mean_ua, 3)] if mean_la is not None else None,
            "bounds_b": [round(mean_lb, 3), round(mean_ub, 3)] if mean_lb is not None else None,
            "intervals_overlap": intervals_overlap,
            "delta": round(_mean(ma) - _mean(mb), 3) if ma else None,
            "a_wins": wins, "b_wins": losses, "ties": ties,
            "sufficient": len(shared) >= MIN_SHARED,
            "shared_items": shared[:40],
        })
    pairwise.sort(key=lambda p: -p["n_shared"])

    # ── the one ranking that is actually a comparison ──
    # Diagnostic mixed-protocol view (`scoring_protocol=all`) must never publish a formal ranking.
    ranking = None
    group = None if scoring_protocol == "all" else _best_group(items_by_harness, MIN_SHARED)
    if group:
        gids, shared = group
        name = {h["harness_id"]: h["display_name"] for h in harnesses}
        # Paired attempted domain = items every harness in the group attempted (scored or failed).
        # Failures inside this paired domain count against completion_rate / adjusted_mean, while
        # failures on unshared suites that peer models never attempted do not distort paired ranking.
        paired_attempted = set.intersection(
            *((set(matrix[h]) | failed_items_by_hid[h]) for h in gids)
        )
        ranking_rows = []
        for h in gids:
            mean_h = _mean([_mean(matrix[h][k]) for k in shared])
            lower_h = _mean([_mean([pair[0] for pair in bounds_matrix[h][k]]) for k in shared])
            upper_h = _mean([_mean([pair[1] for pair in bounds_matrix[h][k]]) for k in shared])
            paired_failed = len(failed_items_by_hid[h] & paired_attempted)
            paired_completed = len(set(matrix[h]) & paired_attempted)
            paired_total = paired_completed + paired_failed
            paired_comp = round(paired_completed / paired_total, 3) if paired_total else None
            ranking_rows.append({
                "harness_id": h,
                "display_name": name.get(h, h),
                "mean": round(mean_h, 3),
                "score_lower": round(lower_h, 3),
                "score_upper": round(upper_h, 3),
                "completion_rate": paired_comp,
                "failed_count": paired_failed,
                "adjusted_mean": round(mean_h * (paired_completed / paired_total), 3) if paired_total else None,
                "n": len(shared),
            })
        ranking_rows.sort(key=lambda r: (-r["mean"], -r["score_lower"], r["harness_id"]))
        if ranking_rows:
            top_lo, top_hi = ranking_rows[0]["score_lower"], ranking_rows[0]["score_upper"]
            for idx, r in enumerate(ranking_rows):
                r["intervals_overlap_leader"] = (
                    False if idx == 0 else bool(r["score_lower"] <= top_hi + 1e-9 and top_lo <= r["score_upper"] + 1e-9)
                )
        ranking = {
            "harness_ids": gids,
            "shared_count": len(shared),
            "shared_items": sorted(shared)[:40],
            "rows": ranking_rows,
        }

    # ── warnings: say out loud when the numbers are not comparable ──
    warnings: list[str] = []
    if ranking is None and len(items_by_harness) > 1:
        best_pair = pairwise[0] if pairwise else None
        detail = f"best overlap is {best_pair['n_shared']} suite(s)" if best_pair else "no overlap at all"
        warnings.append(
            f"No two harnesses share {MIN_SHARED}+ suites ({detail}), so there is no valid "
            f"ranking. The per-harness averages below describe different question sets and "
            f"must not be read as a comparison."
        )
    elif ranking and len(ranking["harness_ids"]) < len(items_by_harness):
        excluded = sorted(set(items_by_harness) - set(ranking["harness_ids"]))
        warnings.append(
            f"Ranked on {ranking['shared_count']} shared suites; "
            f"{len(excluded)} harness(es) excluded for insufficient overlap: {', '.join(excluded)}."
        )
    zero_overlap = [f"{p['a_name']} vs {p['b_name']}" for p in pairwise if p["n_shared"] == 0]
    if zero_overlap:
        warnings.append(
            f"{len(zero_overlap)} harness pair(s) share no suite at all: {'; '.join(zero_overlap[:6])}"
            + (" …" if len(zero_overlap) > 6 else "")
        )
    unmeasurable_total = sum(h["unmeasurable_count"] for h in harnesses)
    if unmeasurable_total:
        warnings.append(
            f"{unmeasurable_total} run(s) are unmeasurable (judge failure, not model failure) "
            f"and are excluded from every mean. Re-judge them to get a score."
        )
    thin = [h["display_name"] for h in harnesses if 0 < h["task_count"] < MIN_SHARED]
    if thin:
        warnings.append(f"Fewer than {MIN_SHARED} scored runs: {', '.join(thin)} — treat as anecdote.")

    # ── tier strata ──
    by_tier: dict[str, list[dict]] = {}
    for tier in TIER_ORDER:
        rows_t = [{
            "harness_id": hid,
            "display_name": stats[hid]["display_name"],
            "n": len(tier_item_scores[hid][tier]),
            "mean": round(_mean([_mean(vals) for vals in tier_item_scores[hid][tier].values()]), 3),
        } for hid in items_by_harness if tier_item_scores[hid].get(tier)]
        if rows_t:
            by_tier[tier] = sorted(rows_t, key=lambda r: -r["mean"])

    # ── admission annotation (advisory: labels suites, never filters or reweights) ──
    # Scored suites always get labeled. On the change board, change-suite scores mostly
    # live in probe artifacts (run_change_experiment), not in this DB — so the board's
    # whole membership domain is annotated too, or the panel would stay empty until
    # change runs land in the app DB.
    scored_suites: set[str] = set()
    for s in stats.values():
        scored_suites |= s["suite_ids"]
    if board == "change":
        from app.services.suite_runner import list_suites
        scored_suites |= {s["id"] for s in list_suites()
                          if s.get("id") and _in_board(s["id"], "change")}
    admission_by_suite = {sid: _admission_of(sid) for sid in sorted(scored_suites)}
    admission_counts: dict[str, int] = {}
    by_admission_status: dict[str, list[str]] = defaultdict(list)
    for sid, st_ in admission_by_suite.items():
        admission_counts[st_] = admission_counts.get(st_, 0) + 1
        by_admission_status[st_].append(sid)

    if scoring_protocol == "all" and excluded_protocol_runs == 0:
        warnings.append(
            "Diagnostic mixed-protocol view (scoring_protocol=all): legacy/checkpoint and "
            "scene_harness runs use different scoring contracts; do not use for formal ranking."
        )
    if below_coverage_runs:
        warnings.append(
            f"{below_coverage_runs} scene_harness run(s) fell below the formal coverage floor "
            f"({int(FORMAL_RANKING_MIN_COVERAGE * 100)}%) and were excluded from formal ranking."
        )
    # §3.4: Surface distinct advisory warnings per non-admitted suite category without hard-blocking.
    for category, label in (
        ("blocked", "blocked"),
        ("stale", "stale"),
        ("pending", "pending"),
        ("not_evaluated", "not_evaluated (no probe_longhorizon admission record)"),
    ):
        suites_in_cat = sorted(by_admission_status.get(category, []))
        if suites_in_cat:
            warnings.append(
                f"Admission [{label}]: {len(suites_in_cat)} suite(s): "
                f"{', '.join(suites_in_cat[:8])}"
                + (" …" if len(suites_in_cat) > 8 else "")
                + "."
            )

    return {
        "board": board,
        "scoring_protocol": scoring_protocol,
        "formal_ranking_min_coverage": FORMAL_RANKING_MIN_COVERAGE,
        "harnesses": harnesses,
        "ranking": ranking,
        "pairwise": pairwise,
        "by_tier": by_tier,
        "tier_order": [t for t in TIER_ORDER if t in by_tier],
        "warnings": warnings,
        "admission": {
            "by_suite": admission_by_suite,
            "counts": admission_counts,
            "by_status": {k: sorted(v) for k, v in by_admission_status.items()},
        },
        "totals": {
            "items_evaluated": len(items_seen),
            "harnesses": len(harnesses),
            "min_shared_for_ranking": MIN_SHARED,
            "unmeasurable_runs": unmeasurable_total,
            "excluded_protocol_runs": excluded_protocol_runs,
            "below_coverage_runs": below_coverage_runs,
        },
    }


@router.get("/diagnostics")
async def get_diagnostics(harness_id: str | None = None, db: AsyncSession = Depends(get_db)):
    """Aggregate failure categories across judge results — reveals the TYPE of weakness.

    Rows with ``evidence_type='not_evaluated'`` are skipped: the judge never returned a
    verdict for those criteria, so counting them as failures would attribute our own
    harness failures to the model. Runs that are wholly unmeasurable are skipped for the
    same reason and reported separately.
    """
    q = select(JudgeResult, ModelRun).join(ModelRun, JudgeResult.run_id == ModelRun.id)
    pairs = (await db.execute(q)).all()
    if harness_id:
        pairs = [(jr, run) for jr, run in pairs if _run_variant(run)[0] == harness_id]

    skipped_not_evaluated = 0
    skipped_unmeasurable = 0
    unmeasurable_runs: dict[str, int] = {}
    kept: list[tuple[JudgeResult, ModelRun]] = []
    for jr, run in pairs:
        if run.status == STATUS_UNMEASURABLE or run.unmeasurable_reason:
            skipped_unmeasurable += 1
            unmeasurable_runs.setdefault(run.id, 0)
            unmeasurable_runs[run.id] += 1
            continue
        if jr.evidence_type in {EVIDENCE_NOT_EVALUATED, "undiscover", "spec_unavailable", "adapter_withheld"}:
            skipped_not_evaluated += 1
            continue
        kept.append((jr, run))

    category_counts: dict[str, int] = {}
    task_map: dict[str, dict] = {}
    for jr, run in kept:
        if not jr.passed:
            cat = jr.failure_category or "unknown"
            category_counts[cat] = category_counts.get(cat, 0) + 1

        tm = task_map.setdefault(run.task_id, {
            "task_id": run.task_id,
            "harness": run.display_name,
            "failed_categories": {},
            "passed": 0,
            "failed": 0,
        })
        if jr.passed:
            tm["passed"] += 1
        else:
            tm["failed"] += 1
            cat = jr.failure_category or "unknown"
            tm["failed_categories"][cat] = tm["failed_categories"].get(cat, 0) + 1

    total_failures = sum(category_counts.values())
    return {
        "total_criteria_judged": len(kept),
        "total_failures": total_failures,
        "excluded_not_evaluated": skipped_not_evaluated,
        "excluded_unmeasurable_rows": skipped_unmeasurable,
        "unmeasurable_run_count": len(unmeasurable_runs),
        "category_counts": dict(sorted(category_counts.items(), key=lambda x: -x[1])),
        "category_pct": {k: round(v / total_failures * 100, 1)
                         for k, v in category_counts.items()} if total_failures else {},
        "per_task": list(task_map.values()),
    }


@router.get("/leaderboard/{harness_id}/history")
async def get_harness_history(harness_id: str, db: AsyncSession = Depends(get_db)):
    """Per-suite results for one harness, newest first.

    Unmeasurable runs are included with ``score: null`` and their reason — hiding them
    would make a harness that the judge kept failing on look like it simply ran fewer
    suites.
    """
    rows = (await db.execute(
        select(ModelRun, EvalTask)
        .join(EvalTask, ModelRun.task_id == EvalTask.id)
        .where(
            # Include cancelled for the same reason as unmeasurable/failed below: hiding them
            # would make a harness look like it ran fewer suites than it actually attempted.
            ModelRun.status.in_([STATUS_COMPLETED, STATUS_UNMEASURABLE, "failed", "cancelled"]),
        )
        .order_by(EvalTask.created_at.desc())
    )).all()

    rows = [(run, task) for run, task in rows if _run_variant(run)[0] == harness_id]

    history = []
    for run, task in rows:
        _, _, generation_config = _run_variant(run)
        history.append({
            "task_id": task.id,
            "suite_id": task.suite_id,
            "prompt_id": task.prompt_id,
            "tier": _tier_of(task.suite_id),
            "prompt": (task.display_title or task.prompt)[:80],
            "status": run.status,
            "score": run.score,
            "unmeasurable_reason": run.unmeasurable_reason,
            "time_s": round((run.generation_time_ms or 0) / 1000, 1),
            "generation_config": generation_config,
            "created_at": task.created_at.isoformat(),
        })
    return history
