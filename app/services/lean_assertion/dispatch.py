"""Dispatch every atom of a task to the channel that can decide it, then report coverage.

The point of this module
------------------------
Channels were built one at a time and wired one at a time, so "what does a task's evaluation
actually cover" had no single answer. This is that answer: one table from atom shape to channel,
one function that runs the channels in cost order, and one report that says, per task, how many
atoms each channel decided and which gaps remain.

The routing table is MEASURED, not aspirational. Each row names the evidence that justified it:

  F6_static        source/code evidence only                    -> 94.2% decisive (189 atoms)
  state            exported fields cover the quantity           -> 80% within feasible (80 atoms)
  state+visual     state AND a frame from the same run          -> 40% decisive (10 attempts)
  F3_visual        rendered frame only                          -> agent, 4/10 on visual atoms
  arrival          needs a deep pre-state by controller         -> 0 decisive on T026/T021
  artifact_gap     the artifact does not export the quantity    -> NOT evaluable, product-side
  transition_gap   the atom IS the transition                   -> NOT evaluable by jumping

A row marked NOT evaluable is reported as a gap with its reason. It is never guessed at.

Cost order matters: static reads no browser, state drives briefly, visual drives and looks, arrival
drives a controller. Running the cheap channels first means the expensive ones see fewer atoms.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

# atom shape -> (channel, measured basis, evaluable?)
# Measured bases, corrected on 2026-11-30 after independent review and re-measurement:
#
#   static       3 of 215 source-only atoms are decidable by a mechanical search (1.4%), down from
#                a claimed 94.2%. All 3 verified against an independent check; a false-PASS rule
#                was removed. The other 212 need a source-READING channel with line citations.
#   state        never measured for ACCURACY; a vacuity probe was added (a predicate already true
#                before the action cannot justify a PASS).
#   state+visual 9,359 atoms declare state AND a frame. Down from 1,896 in this table because the
#                old count excluded `source` from the same check. Agent: 40% decisive on 10
#                attempts, and 3 of its 3 PASSes contradicted their cited frame until an evidence
#                audit was added. Treat as unproven.
#   f3           TRULY frames-only: 361 atoms = 7.6% of the corpus (302 image-only, 30 image+video,
#                29 video-only). The old 401 figure counted atoms that also demand geometry --
#                86.8% of them -- which the ledger could not evidence.
#   arrival      0 decisive on T026/T021.
#   unwired      video-only atoms have no channel that can prove motion from a still frame.
ROUTING = {
    "F6_static": ("static", "1.4% decisive (3/215); all 3 accurate; false-PASS rule removed", True),
    # `state` now routes to the AGENT with a host-evaluated predicate. The scripted route stays
    # reachable as `state_scripted` for the atoms a fixed plan is right for (a temporal or
    # geometric binding the agent cannot express), but it is no longer the default: measured 0
    # decisive on 12 atoms across four providers, with valid 2-3 KB plans returned every time.
    "state": ("state_agent", "host-evaluated predicate; the model's own status is ignored", True),
    "state_scripted": ("state", "0 decisive on T021/T026 (12 atoms, 4 providers)", True),
    "state+visual": ("visual_agent", "40% decisive on 10 attempts; PASSes need an evidence audit",
                     True),
    "F3_visual": ("f3", "361 truly frames-only atoms; agent + host audit, unproven", True),
    "arrival": ("arrival", "0 decisive on T026/T021; needs a controller", True),
    "artifact_gap": ("none", "the artifact does not export the quantity", False),
    "transition_gap": ("none", "the atom IS the transition; jumping destroys the evidence", False),
    "geometry": ("geometry", "probe exists; never produced a decisive verdict", False),
    # Measured twice on T124 with a real browser and a real model, after the agent had been
    # taught to take two frames and after `hold` was fixed to advance the clock: tail-rate
    # ("swings faster as speed increases") and bank-motion ("banks as it turns") both ended
    # UNKNOWN at 11-12 turns even WITH a stationary frame and an 11.0 m/s frame cited together.
    # A rate is not a property of either frame, so this is not a coverage hole a better prompt
    # closes -- it needs sampled frames or a video, which is what the `video` evidence kind is for.
    "rate_or_period": ("none", "a rate/period is not visible in any frame; needs sampled frames",
                       False),
    "unwired": ("none", "video-only: motion cannot be proven from a single frame", False),
}


@dataclass
class Plan:
    """One task's dispatch: which atoms go to which channel, and what cannot be decided."""
    task: str
    buckets: dict = field(default_factory=dict)     # channel -> [atom_id]
    gaps: dict = field(default_factory=dict)        # reason -> [atom_id]
    atoms: int = 0

    def evaluable(self) -> int:
        return sum(len(ids) for channel, ids in self.buckets.items() if channel != "none")

    def summary(self) -> dict:
        return {"task": self.task, "atoms": self.atoms,
                "evaluable": self.evaluable(),
                "coverage": self.evaluable() / self.atoms if self.atoms else 0.0,
                "buckets": {k: len(v) for k, v in sorted(self.buckets.items())},
                "gaps": {k: len(v) for k, v in sorted(self.gaps.items())}}


def classify(atoms_by_id: dict, triage_rows: list[dict], *, task: str = "") -> Plan:
    """Turn the static triage's per-atom channel label into a dispatch plan."""
    plan = Plan(task=task or (triage_rows[0].get("task") if triage_rows else "") or "")
    for row in triage_rows:
        channel, basis, evaluable = ROUTING.get(row["channel"], ("none", "unclassified", False))
        atom_id = row["atom_id"]
        if evaluable and channel != "none":
            plan.buckets.setdefault(channel, []).append(atom_id)
        else:
            # The gap's REASON is the value here: it is what a题面 author has to fix.
            plan.gaps.setdefault(row["why"][:120] or basis, []).append(atom_id)
        plan.atoms += 1
    return plan


async def run_plan(*, plan: Plan, specification: dict, results: list[dict], criteria: list[dict],
                   source, entry, task_prompt, model_call, harness_id, timeout=600,
                   shot_root=None, limits=None, repeats=1):
    """Run the plan's channels in cost order, threading each channel's output into the next.

    ``limits`` caps atoms per channel (useful for a pilot run); the default runs everything the
    plan names. ``repeats`` runs each channel more than once and fuses the outcomes with
    ``fuse()``, because a single agent run is not reliable enough to publish on its own: measured,
    two runs of one atom disagreed.

    Returns ``(results, report)`` where report lists per-channel outcomes.
    """
    from app.services.lean_assertion import recovery

    limits = limits or {}
    report = []

    def announce(msg):
        print(f"  [dispatch] {msg}", flush=True)

    def skipped(channel):
        cap = limits.get(channel)
        if cap is not None and cap <= 0:
            # A deliberately skipped channel still owns atoms; they must carry that reason rather
            # than the seed reason, which would claim something untrue about why they are undecided.
            mark_unreached(results, plan.buckets.get(channel, []),
                           status_reason="channel_skipped_by_policy",
                           reason=f"the {channel} channel was skipped by --limits {channel}=0")
            report.append({"channel": channel, "requested": len(plan.buckets.get(channel, [])),
                           "decided": 0, "skipped": True,
                           "note": "skipped by limits; its atoms are marked channel_skipped"})
            return True
        return False

    async def attempt(channel, label, runner, **kwargs):
        requested = len(plan.buckets.get(channel, []))
        announce(f"{channel}: {label} over {requested} atom(s)")
        cap = limits.get(channel)
        if cap is not None:
            # Not every channel accepts a cap: `recover` (the scripted state route) batches by
            # batch_size instead. Passing max_atoms blindly raised TypeError on the first real
            # dispatch run and every channel reported 0 decided.
            import inspect
            if "max_atoms" in inspect.signature(runner).parameters:
                kwargs["max_atoms"] = cap
        before = _decided(results)
        try:
            out_results, summary = await runner(results=results, **kwargs)
        except Exception as error:  # noqa: BLE001 - one channel must not stop the dispatch
            # The atoms this channel owned would otherwise vanish with neither verdict nor reason.
            mark_unreached(results, plan.buckets.get(channel, []),
                           status_reason=f"channel_failed_{channel}",
                           reason=f"the {channel} channel raised "
                                  f"{type(error).__name__}: {error}"[:400])
            report.append({"channel": channel, "requested": requested, "decided": 0,
                           "error": f"{type(error).__name__}: {error}"[:400],
                           "marked_unreached": requested})
            # attempt() returns (results, report-row) so callers can unpack uniformly. Returning a
            # bare list here raised "not enough values to unpack" one frame up.
            return results, report[-1]
        after = _decided(out_results)
        announce(f"{channel}: decided {after - before} of {requested}")
        report.append({"channel": channel, "label": label, "requested": requested,
                       "decided": after - before,
                       "detail": {k: v for k, v in summary.items()
                                  if k in ("attempted", "decisive", "unavailable",
                                           "visual_agent_attempted", "f3_attempted",
                                           "arrival_attempted", "contract_rejected")}})
        return out_results, report[-1]

    common = dict(specification=specification, criteria=criteria, source=source, entry=entry,
                  task_prompt=task_prompt, model_call=model_call, harness_id=harness_id,
                  timeout=timeout)
    # `results` is supplied by attempt() so every channel sees the previous channel's output.

    if plan.buckets.get("static"):
        # The static channel reads source and needs no browser; it lives in the deterministic
        # module and is driven by the pipeline, so it is reported but not re-run here.
        report.append({"channel": "static", "requested": len(plan.buckets["static"]),
                       "decided": 0,
                       "note": "handled by the scene pipeline's source route, not by recovery"})
    async def run_repeated(channel, label, runner, **kwargs):
        """Run a channel `repeats` times and fuse per atom, instead of trusting one run."""
        if repeats <= 1:
            return await attempt(channel, label, runner, **kwargs)
        from copy import deepcopy as _deepcopy
        import inspect as _inspect_rep
        from app.services import atomic_scene

        cap = limits.get(channel)
        if cap is not None and "max_atoms" in _inspect_rep.signature(runner).parameters:
            kwargs = {**kwargs, "max_atoms": cap}

        announce(f"{channel}: {label} over {len(plan.buckets.get(channel, []))} atom(s), "
                 f"{repeats} repeat(s)")
        outcomes = []
        for index in range(repeats):
            announce(f"{channel}: repeat {index + 1}/{repeats} starting")
            before = _decided(results)
            # Each repeat starts from an isolated copy of the same seed so one run's
            # in-place mutations cannot leak into another repeat.
            seed = _deepcopy(results)
            try:
                out_results, summary = await runner(results=seed, **kwargs)
            except Exception as error:  # noqa: BLE001 - one repeat must not kill the channel
                announce(f"{channel}: repeat {index + 1} failed: {type(error).__name__}")
                out_results, summary = seed, {"error": f"{type(error).__name__}: {error}"[:400]}
            outcomes.append((out_results, summary, _decided(out_results) - before))
            results_after = out_results
        # Build a complete (atom_id, case_id) ledger from the initial seed and every repeat
        # outcome so a missing case in outcomes[-1] never shrinks the denominator.
        fused_report = {"channel": channel, "label": label,
                        "requested": len(plan.buckets.get(channel, [])),
                        "decided": 0, "repeats": repeats, "fused": {}, "fused_cases": {}}
        verdicts_by_key: dict[tuple[str, str | None], list[str]] = {}
        parts_by_key: dict[tuple[str, str | None], list[dict]] = {}
        ledger_order: dict[str, list[tuple[str, str | None]]] = {}
        seed_part_by_key: dict[tuple[str, str | None], dict] = {}
        row_meta_order: list[dict] = []
        seen_criteria: set[str] = set()

        def _is_admissible_decisive(part: dict) -> bool:
            if part.get("status") not in {"PASS", "FAIL"}:
                return False
            if part.get("judgment_completed") is False:
                return False
            reason = str(part.get("unknown_reason") or "").strip().lower()
            if reason == "host_validation_rejected" or part.get("host_validation_rejected") is True:
                return False
            return True

        def _register_row(row: dict, *, from_seed: bool = False) -> None:
            cid = str(row.get("criterion_id") or "")
            if cid not in seen_criteria:
                seen_criteria.add(cid)
                row_meta_order.append(_deepcopy(row))
            order = ledger_order.setdefault(cid, [])
            for part in row.get("diagnostics") or []:
                aid = part.get("atom_id")
                if aid is None:
                    continue
                key = (aid, part.get("case_id"))
                if key not in order:
                    order.append(key)
                if from_seed or key not in seed_part_by_key:
                    seed_part_by_key[key] = _deepcopy(part)

        for row in results or []:
            _register_row(row, from_seed=True)
        for out_results, _summary, _delta in outcomes:
            for row in out_results or []:
                _register_row(row, from_seed=False)

        all_keys: list[tuple[str, str | None]] = [
            key for keys in ledger_order.values() for key in keys
        ]
        for out_results, _summary, _delta in outcomes:
            seen_in_run: dict[tuple[str, str | None], dict] = {}
            for row in out_results or []:
                for part in row.get("diagnostics") or []:
                    aid = part.get("atom_id")
                    if aid is not None:
                        seen_in_run[(aid, part.get("case_id"))] = part
            for key in all_keys:
                part = seen_in_run.get(key)
                if part is None:
                    missing_part = _deepcopy(seed_part_by_key[key])
                    missing_part["status"] = "UNKNOWN"
                    missing_part["judgment_completed"] = False
                    missing_part["unknown_reason"] = "missing_repeat_case"
                    missing_part["evidence_refs"] = []
                    verdicts_by_key.setdefault(key, []).append("UNKNOWN")
                    parts_by_key.setdefault(key, []).append(missing_part)
                    continue
                status = part.get("status")
                if status in {"PASS", "FAIL"} and not _is_admissible_decisive(part):
                    verdicts_by_key.setdefault(key, []).append("UNKNOWN")
                    parts_by_key.setdefault(key, []).append(part)
                elif status in {"PASS", "FAIL", "UNKNOWN"}:
                    verdicts_by_key.setdefault(key, []).append(status)
                    parts_by_key.setdefault(key, []).append(part)
                else:
                    verdicts_by_key.setdefault(key, []).append("UNKNOWN")
                    parts_by_key.setdefault(key, []).append(part)

        fused_by_key: dict[tuple[str, str | None], dict] = {}
        for key, verdicts in verdicts_by_key.items():
            fused = fuse(verdicts)
            fused_by_key[key] = fused
            case_label = f"{key[0]}/{key[1]}" if key[1] is not None else str(key[0])
            fused_report["fused_cases"][case_label] = fused
            prev = fused_report["fused"].get(key[0])
            if prev is None or prev.get("status") == "PASS" or fused.get("status") == "FAIL":
                fused_report["fused"][key[0]] = fused
            if fused["status"] in {"PASS", "FAIL"}:
                fused_report["decided"] += 1

        by_criterion = {c["id"]: c for c in (criteria or []) if isinstance(c, dict) and "id" in c}
        last_rows_by_cid = {
            str(r.get("criterion_id") or ""): r for r in (outcomes[-1][0] or [])
        }
        rebuilt = []
        for template_row in row_meta_order:
            cid = str(template_row.get("criterion_id") or "")
            row = _deepcopy(last_rows_by_cid.get(cid) or template_row)
            last_parts_by_key = {
                (p.get("atom_id"), p.get("case_id")): p
                for p in (row.get("diagnostics") or [])
                if p.get("atom_id") is not None
            }
            row_changed = len(last_parts_by_key) != len(ledger_order.get(cid, []))
            new_diags = []
            for key in ledger_order.get(cid, []):
                part = last_parts_by_key.get(key) or _deepcopy(seed_part_by_key[key])
                if key not in fused_by_key:
                    new_diags.append(part)
                    continue
                fused = fused_by_key[key]
                verdicts = verdicts_by_key[key]
                if fused["status"] in {"PASS", "FAIL"}:
                    decisive_count = verdicts.count(fused["status"])
                    if len(verdicts) >= 2 and decisive_count * 2 <= len(verdicts):
                        # Require a strict majority of planned repeats before publishing a decisive
                        # verdict (e.g., 1 PASS + 1 UNKNOWN in 2 repeats is incomplete, not PASS).
                        updated = _deepcopy(part)
                        updated["status"] = "UNKNOWN"
                        updated["judgment_completed"] = False
                        updated["unknown_reason"] = "repeat_incomplete"
                        updated["evidence_refs"] = []
                        updated["reasoning"] = (str(updated.get("reasoning") or "") +
                                                f" [withheld incomplete repeat: "
                                                f"{','.join(verdicts)}]")[:2000]
                        new_diags.append(updated)
                        row_changed = True
                        continue
                    admissible_parts = [
                        p for p in parts_by_key[key]
                        if p.get("status") == fused["status"] and _is_admissible_decisive(p)
                    ]
                    if not admissible_parts:
                        updated = _deepcopy(part)
                        updated["status"] = "UNKNOWN"
                        updated["judgment_completed"] = False
                        updated["unknown_reason"] = "host_validation_rejected"
                        updated["evidence_refs"] = []
                        new_diags.append(updated)
                        row_changed = True
                        continue
                    winner = next(
                        (p for p in admissible_parts if p.get("evidence_refs")),
                        admissible_parts[0],
                    )
                    updated = _deepcopy(winner)
                    updated["status"] = fused["status"]
                    updated["judgment_completed"] = True
                    updated["unknown_reason"] = None
                    updated["reasoning"] = (str(updated.get("reasoning") or "") +
                                            f" [fused from {len(verdicts)} runs: "
                                            f"{','.join(verdicts)}]")[:2000]
                    new_diags.append(updated)
                    row_changed = True
                elif (
                    part.get("status") in {"PASS", "FAIL"}
                    or key not in last_parts_by_key
                    or fused.get("unknown_reason") == "repeat_incomplete"
                ):
                    # A run decided it but the runs disagreed (or the last repeat dropped the case):
                    # withdraw the verdict rather than publishing one of them or dropping the case.
                    updated = _deepcopy(part)
                    updated["status"] = "UNKNOWN"
                    updated["judgment_completed"] = False
                    updated["unknown_reason"] = fused.get("unknown_reason") or "repeat_disagreement"
                    updated["evidence_refs"] = []
                    new_diags.append(updated)
                    row_changed = True
                else:
                    new_diags.append(part)
            row["diagnostics"] = new_diags
            criterion = by_criterion.get(row.get("criterion_id"))
            if row_changed:
                rebuilt_row = None
                if criterion is not None:
                    try:
                        rebuilt_row = atomic_scene.parent_row(criterion, row["diagnostics"])
                    except Exception:  # noqa: BLE001 - fall back to conservative status sync
                        rebuilt_row = None
                if rebuilt_row is None:
                    statuses = {p.get("score_status", p.get("status")) for p in row["diagnostics"]}
                    new_status = (
                        "FAIL" if "FAIL" in statuses
                        else "BLOCKED_ADAPTER" if "BLOCKED_ADAPTER" in statuses
                        else "UNKNOWN" if "UNKNOWN" in statuses
                        else "PASS" if statuses else "UNKNOWN"
                    )
                    row["scene_status"] = "EVALUATION_BLOCKED" if new_status == "BLOCKED_ADAPTER" else new_status
                    row["passed"] = (new_status == "PASS")
                    if new_status == "UNKNOWN":
                        row["evidence_type"] = "undiscover"
                    elif new_status == "BLOCKED_ADAPTER":
                        row["evidence_type"] = "adapter_withheld"
                    row["judgments_completed"] = bool(row["diagnostics"]) and all(
                        p.get("judgment_completed") is True for p in row["diagnostics"]
                        if p.get("atom_id") is not None
                    )
                    rebuilt.append(row)
                else:
                    rebuilt.append(rebuilt_row)
            else:
                rebuilt.append(row)
        return rebuilt, fused_report

    if plan.buckets.get("state") and not skipped("state"):
        results, rep = await run_repeated("state", "scripted state assertion", recovery.recover,
                                          **common)
        report.append(rep)
    if plan.buckets.get("state_agent") and not skipped("state_agent"):
        # No browser-driving plan is written here: the agent decides each step, and the HOST
        # derives the verdict by evaluating the agent's predicate. A verdict this channel cannot
        # mechanize stays UNKNOWN by construction, so it never publishes an opinion.
        results, rep = await run_repeated("state_agent", "agent: host-evaluated predicate",
                                          recovery.recover_state_agent,
                                          shot_root=_sub(shot_root, "state-agent"), **common)
        report.append(rep)
    if plan.buckets.get("visual_agent") and not skipped("visual_agent"):
        results, rep = await run_repeated("visual_agent", "agent: state + screenshot",
                                          recovery.recover_visual_agent,
                                          shot_root=_sub(shot_root, "visual"), **common)
        report.append(rep)
    if plan.buckets.get("f3") and not skipped("f3"):
        results, rep = await run_repeated("f3", "agent: pure visual", recovery.recover_f3,
                                          shot_root=_sub(shot_root, "f3"), **common)
        report.append(rep)
    if plan.buckets.get("arrival") and not skipped("arrival"):
        results, rep = await run_repeated("arrival", "controller arrival",
                                          recovery.recover_arrival,
                                          shot_root=_sub(shot_root, "arrival"), **common)
        report.append(rep)

    expected = [atom_id for ids in plan.buckets.values() for atom_id in ids]
    terminal = verify_terminal(results, expected)
    if not terminal["ok"]:
        # Publish-blocking, and loud: this is the check that converts "the evaluator stopped" into
        # a named, per-atom explanation.
        announce(f"TERMINAL CHECK FAILED: {terminal['detail']}")
    return results, {"plan": plan.summary(), "channels": report,
                     "decided_total": _decided(results), "terminal": terminal}


def _sub(root, name):
    if root is None:
        return None
    path = Path(root) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _decided(results) -> int:
    total = 0
    for row in results or []:
        for part in row.get("diagnostics") or []:
            if part.get("atom_id") and part.get("status") in {"PASS", "FAIL"}:
                total += 1
    return total


__all__ = ["ROUTING", "Plan", "classify", "run_plan"]

def fuse(verdicts: list[str]) -> dict:
    """Combine independent runs of the SAME atom into one published status.

    Measured on T023: two runs of the agent path returned PASS and FAIL on the same atom with the
    same target. That is not noise to average away -- it is the case the repeat machinery exists
    for. The rule is the one the scene pipeline already uses:

      * unanimous PASS/FAIL -> that status
      * any disagreement    -> UNKNOWN with repeat_disagreement (a third run may break the tie)
      * nothing decisive    -> UNKNOWN

    Reporting either run alone would publish a coin flip as a result.
    """
    decided = [v for v in verdicts if v in {"PASS", "FAIL"}]
    if not decided:
        return {"status": "UNKNOWN", "unknown_reason": "no_decisive_run",
                "runs": len(verdicts)}
    passes, fails = decided.count("PASS"), decided.count("FAIL")
    if passes and fails:
        # A STRICT majority decides; a tie does not. Measured need: three runs returning
        # PASS/FAIL/PASS must publish PASS, and two runs returning PASS/FAIL must publish
        # UNKNOWN. Treating 2:1 as a disagreement was wrong -- it discards a real majority.
        if passes * 2 > len(verdicts):
            return {"status": "PASS", "unknown_reason": None, "runs": len(verdicts),
                    "verdicts": verdicts}
        if fails * 2 > len(verdicts):
            return {"status": "FAIL", "unknown_reason": None, "runs": len(verdicts),
                    "verdicts": verdicts}
        return {"status": "UNKNOWN", "unknown_reason": "repeat_disagreement",
                "runs": len(verdicts), "verdicts": verdicts}
    # Require a strict majority of all planned runs before publishing a decisive verdict so an
    # incomplete split (e.g. 1 PASS + 1 UNKNOWN out of 2 repeats) never publishes as PASS/FAIL.
    status = "PASS" if passes else "FAIL"
    decisive_count = passes if passes else fails
    if len(verdicts) >= 2 and decisive_count * 2 <= len(verdicts):
        return {"status": "UNKNOWN", "unknown_reason": "repeat_incomplete",
                "runs": len(verdicts), "incomplete_runs": len(verdicts) - len(decided),
                "verdicts": verdicts}
    if len(decided) == len(verdicts):
        return {"status": status, "unknown_reason": None, "runs": len(verdicts)}
    return {"status": status, "unknown_reason": None, "runs": len(verdicts),
            "incomplete_runs": len(verdicts) - len(decided)}


__all__ = [name for name in __all__ if name != "__all__"] + ["fuse"]

# --------------------------------------------------------------------------------------------
# The invariant: no atom may end without a named outcome.
#
# This is the whole answer to "the evaluator is too fragile and keeps stopping". Five measured
# failure shapes were possible before it existed:
#
#   silent zero    a channel raised TypeError on every call and reported decided=0 -- which reads
#                  as "nothing to decide" when in truth nothing was tried;
#   silent hang    a 38-minute run at 0.0% CPU with a 0-byte log;
#   contagion      parent_row raised KeyError on one bad diagnostic and the process exited 1,
#                  discarding every verdict already reached;
#   no terminal    a channel skipped by `limits=0` left its atoms with neither a verdict nor a
#                  reason -- they simply vanished from the report;
#   hollow success a static state and a 404 page both "agreed across repeats".
#
# This function closes the fourth: it refuses to call a result complete unless every declared atom
# carries PASS, FAIL, or UNKNOWN with a non-empty reason. It never invents a verdict; it only makes
# an absence visible.
# --------------------------------------------------------------------------------------------
TERMINAL = {"PASS", "FAIL", "UNKNOWN"}


def verify_terminal(results, expected_atom_ids) -> dict:
    """Every expected atom must carry PASS, FAIL, or UNKNOWN with a reason.

    Returns ``{"ok", "missing", "reasonless", "counts", "detail"}``. ``missing`` lists atoms that
    appear nowhere; ``reasonless`` lists UNKNOWN atoms whose reason is empty. Callers should refuse
    to publish when ``ok`` is False, because a publish is what makes the gap permanent.
    """
    expected = [str(a) for a in expected_atom_ids]
    seen_cases: dict[tuple[str, str], str | None] = {}
    seen_atoms: set[str] = set()
    non_terminal_atoms: set[str] = set()
    reasonless: list[str] = []
    for row in results or []:
        for part in row.get("diagnostics") or []:
            atom_id = part.get("atom_id")
            if atom_id is None:
                continue
            atom_str = str(atom_id)
            case_str = str(part.get("case_id") or part.get("id") or "default")
            seen_atoms.add(atom_str)
            status = part.get("status")
            if status not in TERMINAL:
                # BLOCKED_ADAPTER and friends are not a terminal outcome for coverage purposes;
                # never let a sibling PASS case mask an unresolved non-terminal case on the same atom.
                seen_cases[(atom_str, case_str)] = None
                non_terminal_atoms.add(atom_str)
                continue
            seen_cases[(atom_str, case_str)] = status
            if status == "UNKNOWN" and not str(part.get("unknown_reason") or "").strip():
                reasonless.append(atom_str)
    missing = [a for a in expected if a not in seen_atoms or a in non_terminal_atoms]
    counts: dict[str, int] = {}
    for status in seen_cases.values():
        if status:
            counts[status] = counts.get(status, 0) + 1
    return {"ok": not missing and not reasonless,
            "missing": missing,
            "reasonless": reasonless,
            "counts": counts,
            "expected": len(expected),
            "detail": ("every atom has a terminal outcome" if not missing and not reasonless
                       else f"{len(missing)} atom(s) with no outcome, "
                            f"{len(reasonless)} UNKNOWN without a reason")}


def mark_unreached(results, atom_ids, *, status_reason: str, reason: str) -> list[dict]:
    """Give atoms that a channel never reached a truthful UNKNOWN instead of leaving them blank.

    Used when a channel crashes or is deliberately skipped: its atoms keep the reason that
    actually applies, rather than a seed reason that would misrepresent what happened.
    """
    wanted = {str(a) for a in atom_ids}
    touched = 0
    for row in results or []:
        row_touched = False
        for part in row.get("diagnostics") or []:
            if str(part.get("atom_id")) not in wanted:
                continue
            if part.get("status") in {"PASS", "FAIL", "BLOCKED_ADAPTER"}:
                continue          # never overwrite a real verdict or adapter block
            part["status"] = "UNKNOWN"
            part["judgment_completed"] = False
            part["unknown_reason"] = status_reason
            part["reasoning"] = reason[:1000]
            touched += 1
            row_touched = True
        if row_touched and row.get("scene_status") == "PASS":
            row["scene_status"] = "UNKNOWN"
            row["passed"] = False
            row["evidence_type"] = "undiscover"
            row["judgments_completed"] = False
    return results


__all__ = [name for name in __all__ if name != "__all__"] + ["TERMINAL", "verify_terminal",
                                                              "mark_unreached"]
