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
ROUTING = {
    "F6_static": ("static", "94.2% decisive on 189 atoms", True),
    "state": ("state", "80% within the feasible subset", True),
    "state+visual": ("visual_agent", "40% decisive on 10 attempts", True),
    "F3_visual": ("f3", "agent visual, 4/10 on visual atoms", True),
    "arrival": ("arrival", "0 decisive on T026/T021; needs a controller", True),
    "artifact_gap": ("none", "the artifact does not export the quantity", False),
    "transition_gap": ("none", "the atom IS the transition; jumping destroys the evidence", False),
    "geometry": ("geometry", "probe exists; never produced a decisive verdict", False),
    "unwired": ("none", "video/audio evidence has no channel", False),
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
                   shot_root=None, limits=None):
    """Run the plan's channels in cost order, threading each channel's output into the next.

    ``limits`` caps atoms per channel (useful for a pilot run); the default runs everything the
    plan names. Returns ``(results, report)`` where report lists per-channel outcomes.
    """
    from app.services.lean_assertion import recovery

    limits = limits or {}
    report = []

    async def attempt(channel, label, runner, **kwargs):
        requested = len(plan.buckets.get(channel, []))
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
            report.append({"channel": channel, "requested": requested, "decided": 0,
                           "error": f"{type(error).__name__}: {error}"[:400]})
            return results
        after = _decided(out_results)
        report.append({"channel": channel, "label": label, "requested": requested,
                       "decided": after - before,
                       "detail": {k: v for k, v in summary.items()
                                  if k in ("attempted", "decisive", "unavailable",
                                           "visual_agent_attempted", "f3_attempted",
                                           "arrival_attempted", "contract_rejected")}})
        return out_results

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
    if plan.buckets.get("state"):
        results = await attempt("state", "scripted state assertion", recovery.recover, **common)
    if plan.buckets.get("visual_agent"):
        results = await attempt("visual_agent", "agent: state + screenshot",
                                recovery.recover_visual_agent,
                                shot_root=_sub(shot_root, "visual"), **common)
    if plan.buckets.get("f3"):
        results = await attempt("f3", "agent: pure visual",
                                recovery.recover_f3, shot_root=_sub(shot_root, "f3"), **common)
    if plan.buckets.get("arrival"):
        results = await attempt("arrival", "controller arrival",
                                recovery.recover_arrival,
                                shot_root=_sub(shot_root, "arrival"), **common)

    return results, {"plan": plan.summary(), "channels": report,
                     "decided_total": _decided(results)}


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
    if len(set(decided)) == 1 and len(decided) == len(verdicts):
        return {"status": decided[0], "unknown_reason": None, "runs": len(verdicts)}
    if len(set(decided)) == 1:
        # All decisive runs agree, but some run was not decisive: still a result, with the
        # coverage recorded rather than hidden.
        return {"status": decided[0], "unknown_reason": None, "runs": len(verdicts),
                "incomplete_runs": len(verdicts) - len(decided)}
    return {"status": "UNKNOWN", "unknown_reason": "repeat_disagreement",
            "runs": len(verdicts), "verdicts": verdicts}


__all__ = [name for name in __all__ if name != "__all__"] + ["fuse"]
