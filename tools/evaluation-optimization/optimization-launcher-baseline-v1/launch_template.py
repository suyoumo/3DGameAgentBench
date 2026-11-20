"""HardBench37 shared hardened launcher BASELINE TEMPLATE (optimization P0-A).

Parameterized single-file launcher for one bounded, one-shot dispatch of a
frozen prebuilt-candidate batch. Everything a preparation used to hand-clone
(and get wrong ~25% of the time - Q2/Q3 of the 2026-11-16 audit) is either
parameterized in a launch profile JSON or mechanized here:

MANDATORY COMPONENTS (each pinned to a reviewed precedent):
  1. Per-call-type model-condition guard: acquire-NNNN calls must carry the
     frozen candidate's uniform decision_timeout_s (schema cap 180, strictly
     below the transport timeout); every other call type (review-1,
     judgment-*) must carry the policy timeout_seconds. The harness binding is
     absolute in both branches. [precedent: GLM v84 fix for the v83 blind
     guard (preparation-glm-t021-trio-v83-poincare/launch_main_once.py:437),
     T092 v95/v96/v97 guard (preparation-minimax-t092-c10-1-v97-poincare/
     launch_main_once.py:399-407)]
  2. Slot counting = scenarios x atomic_checks x 2 independent repeats, proven
     as a THREE-LAYER SET EQUIVALENCE: planned slot names derived from the
     frozen registry plan == atom_cases*2 == the slot files on disk == the
     guard ledger slots. [precedent: T012 duo v87 fix for the v86 atom-case
     miscount (preparation-minimax-t012-duo-v86-poincare/launch_main_once.py
     :331), T092 v97 planned_jobs/verify_judgments]
  3. Acceptance generated SYNCHRONOUSLY AFTER material construction:
     expected_acceptance() reads the live material pins (never a not-yet-built
     manifest -> no sha=None records), every *_sha256 field must be 64-hex,
     and --launch demands byte-semantic equality with the freshly recomputed
     expectation (a stale template after any re-pin fails loudly).
     [precedent: T012 duo v85 (sha=None at import time) and GLM duo v87 F2
     (template not regenerated after the re-pin chain) - both refused here]
  4. Parameter env pinning: JUDGE_API_PROTOCOL / JUDGE_REASONING_EFFORT /
     JUDGE_MAX_OUTPUT_TOKENS are pinned to the frozen policy before the run;
     a contradictory pre-existing value stops loudly (the stage/scene
     identities recompute under these env vars - an env drift would deadlock
     the imported receipts). [precedent: T092 v97 launch() env pin block]
  5. Send gate: an asyncio.Semaphore(effective_send_gate) wraps EVERY model
     send; peak in-flight is recorded and asserted at completion.
     [precedent: GLM next3 v90 send_gated (preparation-glm-next3-v90-poincare/
     launch_main_once.py:661-669), GLM duo v97 Semaphore(2) night cap]
  6. Latch: exclusive launch-claim.json (os.link), exclusive
     <output>.dispatch.json reservation, formal-OUTPUT preexistence refusal,
     first-failure latch ("no further calls"), terminal states
     RESERVED_NO_REFUND / STOPPED_NO_REFUND / COMPLETED_NO_RELAUNCH - plus
     the PER-PARENT SELF-HEAL: an evaluation-point failure latches only
     ITS parent and the batch continues with the next parent. Families:
     independent-review rejection or review-call failure (failed=
     "review_rejected"/"review_exception:<type>", the v103/v108/v109/v111
     first-parent batch kills), capture death or evidence-channel refusal
     (failed="capture_failure:<type>"/"channel_gate:<problem>", the
     v104/v105/v106 batch kills) and judgment-stage local infra outage
     (failed="judgment_failure:service|rate_limit" - judge_checkpoint
     raises JudgeInfrastructureInterrupted after recording per-slot
     casualties and the unsent queue; the casualty/unsent shapes are the
     only incomplete slots accepted post-run). Every skipped parent is
     recorded in a call_ledger-shaped per-family ledger, its residual
     sends are refused non-latching (ParentSkipped), its judgment envelope
     is deducted from the send whitelist (minus nothing for judgment
     casualties - their dispatched sends are accounted), and each parent
     gets a traceable terminal (COMPLETED / REVIEW_REJECTED /
     CAPTURE_FAILED / JUDGMENT_FAILED). A run with any per-parent failure
     ends PARTIAL_COMPLETED_WITH_FAILURES; COMPLETED_NO_RELAUNCH demands
     zero failures. The stop-latch is preserved for the burn/mixing-
     protection classes ONLY: the global model-call hard ceiling, sends
     outside the derived whitelist, and identity/acceptance/pinning
     violations - plus credential/class infra outages (auth/quota/
     access_denied/binary_missing), where the driver stops the shared
     credentials pool-wide anyway.
     [precedent: v90/v97 Guard claim+reservation; audited in the v86 carson
     report "latches" finding; demotion of the evaluation-point batch
     kills: 4 of 8 p6 waves (v103/v108/v109/v111) died to a first-parent
     review rejection and 3 (v104/v105/v106) to capture deaths, while the
     historical pool's true material-defect rate is 20-40%]
  7. Anti-resend: every judgment dispatch must be inside the derived-and-
     pinned send whitelist; imported slots may never re-send; duplicate slot
     identity is refused; an imported review permits zero fresh review calls;
     post-run the ledger must equal the whitelist exactly (one-shot), minus
     the never-sent gated slots and a review-rejected parent's entire
     envelope (component 6's per-parent review skip).
     [precedent: GLM next3 v90 T023_ALLOWED_SENDS (preparation-glm-next3-v90-
     poincare/launch_main_once.py:711-714), GLM c6x8 v99 nine-name whitelist,
     T092 v97 review-import]
  8. Identity policy is XOR - fresh OR frozen-continuation, never mixed:
     a "fresh" profile may not import any receipt; a "frozen-continuation"
     profile must reuse the ORIGINAL batch manifest/registry bytes (sha-pinned
     to the origin frozen-batch receipt) and every import origin must bind
     the same batch. The offline proof is the v89 three-way equality: a
     prepare-only recompute of the frozen-batch identity must be byte-equal
     to the origin receipt. [precedent: GLM v89 / T092 v96 / c6x8 v99 fixes
     for the duo v88, T092 v95 and c6x8 v98 "Frozen parent changed"
     deadlocks; executable negative proof: test_realpath_template.py]
  9. Trigger gate (pre-judgment, same layer as the channel gate): for every
     scenario the captured runtime evidence must show trigger traces - the
     runtime actions trajectory covers the plan's action sequence (an
     adaptive scenario instead needs a non-empty actually-decided
     trajectory), a ready_js achievement snapshot (preparation.validated with
     its archived readiness), and a non-empty observe projection. A case
     without trigger traces is NEVER sent for judgment: its slots are
     pre-written through the driver's own preflight_error skip contract as
     UNKNOWN-with-reason ("not_triggered: ..."), the guard refuses any
     residual send non-latching (NotTriggered), and the batch continues.
     Conservative by design: never stops the batch, spends zero API calls,
     stays re-judgeable, results land in launch-state next to
     channel_report for audit.
 10. Grouped judgment + re-judge PREP BRANCH (default OFF; experimental value
     of policy.judgment_grouping, pending the diagnostic-grouped-exp three-
     threshold conclusion): in "grouped" mode the launcher derives a per-
     group send envelope (judgment-<group>-rN-a1, one-shot a1; the frozen
     driver enumerates the compatibility groups itself and the launcher
     verifies the retained judgment-groups.json against the frozen plan
     post-run), reuses the trigger gate before any send, and schedules one
     single re-judge slot (judgment-<slot>-a2, counted in the budget) for
     every case whose grouped verdict is UNKNOWN or whose accepted group
     contains a FAIL. The default "single" keeps the exact baseline
     behavior; dual-judgment independence (two votes, two calls) is asserted
     in both modes.

--check is strictly offline: zero model calls, zero credential reads, no
claim or reservation files. MAIN alone may --launch with a fresh
main-acceptance.json written by write_acceptance_template.py AFTER the
materials exist.

Zero API, zero credentials by construction in every non---launch path.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack, contextmanager
from functools import wraps
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ACTOR = ROOT / "actor-evidence-v61"
PROFILES = HERE / "profiles"

PROFILE_SCHEMA = "hardbench37-launcher-profile/v1"
GUARD_STATE_SCHEMA = "hardbench37-launcher-guard-state/v1"
DISPATCH_SCHEMA = "hardbench37-launcher-dispatch/v1"
ACCEPTANCE_SCHEMA = "hardbench37-launcher-main-acceptance/v1"
CONTINUATION_SCHEMA = "hardbench37-launcher-continuation/v1"
JUDGMENT_ALIAS = re.compile(r"^judgment-(\d{4})-r([12])-a(\d+)$")
GROUP_ALIAS = re.compile(r"^judgment-(g\d{4})-r([12])-a1$")
ACQUIRE_ALIAS = re.compile(r"^acquire-(\d{4})$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
POLICY_KEYS = (
    "harness", "base_url", "api_protocol", "transport", "reasoning_effort",
    "max_output_tokens", "max_output_tokens_ceiling", "timeout_seconds",
    "max_attempts", "concurrency", "browser_concurrency", "parent_concurrency",
    "requests_per_minute", "judgment_grouping",
)
# judgment_grouping: "single" (default - the exact baseline behavior) or
# "grouped" (the experimental diagnostic-grouped-exp value). The frozen
# driver's own vocabulary for a grouped run is "scene"; DRIVER_GROUPING is
# the asserted mapping at manifest-policy equality.
GROUPING_MODES = ("single", "grouped")
DRIVER_GROUPING = {"single": "single", "grouped": "scene"}
NOT_TRIGGERED_PREFIX = "not_triggered:"
IDENTITY_MODES = ("fresh", "frozen-continuation")
IMPORT_KINDS = ("review", "evidence")
# Capture-side state a REVIEW-kind import must never carry: the capture runs
# fresh in this run (T092 v97 materialize_review forbidden list).
FORBIDDEN_REVIEW_IMPORT_ENTRIES = (
    "acquisition-attempts.json", "candidate-failure.json",
    "scene-capture-identity.json", "runtime.json", "capture-runs", "game",
    "interventions.json", "evaluation-record.json", "validation-status.json",
)


class Stopped(ValueError):
    """The launcher refused to proceed; the run latches STOPPED_NO_REFUND."""


class NotTriggered(ValueError):
    """A judgment send was refused because its scenario shows no trigger
    trace in the captured runtime evidence (trigger gate, component 9).

    Deliberately NON-LATCHING and ValueError-born: the frozen driver's
    per-attempt handler catches exactly this exception family, records the
    slot as UNKNOWN with this reason and moves on to the next case - the
    batch is not stopped, zero API calls are spent and the case stays
    re-judgeable. This is the conservative counterpart of the latching
    channel gate refusal."""


# The per-parent skip failure vocabulary (component 6, the r12-interaction
# self-heal contract): every EVALUATION-POINT failure is owned by ITS
# parent - a rejected or failed independent review ("review_rejected" /
# "review_exception:<type>"), a capture death ("capture_failure:<type>" -
# plan/environment mismatch, adaptive transmission death, capture
# InvalidAttempt; v104/v105/v106) or an evidence-channel refusal
# ("channel_gate:<problem>"), and a judgment-stage infra outage
# ("judgment_failure:<kind>"). A skipped parent leaves ZERO further
# authorized calls, so there is no spend left to protect. The latching
# stop is preserved for the burn/mixing-protection classes ONLY: the
# global model-call hard ceiling, sends outside the derived whitelist,
# and identity/acceptance/pinning violations (frozen-material integrity).
REVIEW_FAILURE_PREFIXES = ("review_rejected", "review_exception:")
CAPTURE_FAILURE_PREFIXES = ("capture_failure:", "channel_gate:")
JUDGMENT_FAILURE_PREFIXES = ("judgment_failure:",)
# The driver's own local-outage family (run_artifact_validation.run_parent
# local_outage): infra kinds both sides agree never pause the shared pool.
# Credential/class-quota outages (auth/quota/access_denied/binary_missing)
# stay latching here - the driver itself stops the shared credentials for
# them, so per-parent healing would only misreport a pool-wide stop.
JUDGMENT_CASUALTY_KINDS = ("service", "rate_limit")

PARENT_TERMINAL_BY_FAMILY = {
    "review": "REVIEW_REJECTED", "capture": "CAPTURE_FAILED",
    "judgment": "JUDGMENT_FAILED",
}


def failure_family(failed):
    """Classify a parent's failed marker into its per-parent family
    ("review" / "capture" / "judgment"); None for anything else."""
    if not isinstance(failed, str):
        return None
    for family, prefixes in (("review", REVIEW_FAILURE_PREFIXES),
                             ("capture", CAPTURE_FAILURE_PREFIXES),
                             ("judgment", JUDGMENT_FAILURE_PREFIXES)):
        if failed.startswith(prefixes):
            return family
    return None


def is_review_failure(failure) -> bool:
    """True for the per-parent review-skip failure strings (and only them)."""
    return isinstance(failure, str) and failure.startswith(REVIEW_FAILURE_PREFIXES)


def is_per_parent_failure(failure) -> bool:
    """True for every per-parent self-heal failure family (component 6)."""
    return failure_family(failure) is not None


class ParentSkipped(ValueError):
    """A model call was attempted for a parent that was skipped by a
    per-parent failure (review rejection / capture death / judgment infra
    outage - component 6's self-heal contract).

    Deliberately NON-LATCHING and ValueError-born (the NotTriggered
    contract): the frozen driver already treats every evaluation-point
    failure as per-parent ("let unrelated queued parents run", its own
    stage_call comment) - the historical batch kills (v103/v108/v109/v111
    first-parent review rejections; v104/v105/v106 capture deaths) were
    purely the guard's first-failure latch turning every later parent's
    first reserve_call into a pool-wide pause. A skipped parent has zero
    authorized downstream calls, so a residual send attempt is refused
    per-attempt and the batch moves on to the next parent."""


# ------------------------------------------------------------------ io helpers

def sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value, *, exclusive=False):
    path = Path(path)
    raw = (json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False)
           + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            if exclusive:
                if os.path.lexists(path):
                    raise Stopped(f"Refusing to overwrite existing latch file: {path.name}")
                os.link(temporary, path)
            else:
                os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def root_path(relative) -> Path:
    path = Path(relative)
    return path if path.is_absolute() else ROOT / path


# ------------------------------------------------------------------- profile

def load_profile(path) -> dict:
    """Strict load + structural validation of a launch profile.

    The profile is the ONLY parameterization surface: provider/model/endpoint
    (policy.harness/base_url), identity strategy (fresh XOR frozen-
    continuation), slot whitelist, budget ceilings, concurrency and the send
    gate. Anything the profile cannot express must be changed in this file,
    never cloned around it.
    """
    path = Path(path)
    if not path.is_file():
        raise Stopped(f"Launch profile is missing: {path}")
    profile = read(path)
    if (profile.get("schema") != PROFILE_SCHEMA
            or not isinstance(profile.get("extension_id"), str)
            or not isinstance(profile.get("output_name"), str)):
        raise Stopped("Profile is not a hardbench37-launcher-profile/v1 document")
    if "/" in profile["output_name"] or profile["output_name"].startswith("."):
        raise Stopped("output_name must be a bare directory name under the workspace root")
    policy = profile.get("policy")
    if not isinstance(policy, dict) or any(key not in policy for key in POLICY_KEYS):
        raise Stopped("Profile policy is missing frozen-policy keys")
    if (policy["max_attempts"] < 1 or policy["timeout_seconds"] <= 0
            or policy["judgment_grouping"] not in GROUPING_MODES):
        raise Stopped("Profile policy violates the one-shot frozen semantics "
                      "(judgment_grouping must be single or grouped)")
    identity = profile.get("identity")
    if not isinstance(identity, dict) or identity.get("policy_mode") not in IDENTITY_MODES:
        raise Stopped("identity.policy_mode must be exactly one of "
                      "fresh / frozen-continuation (they cannot be mixed)")
    for key in ("manifest", "registry"):
        if not identity.get(key):
            raise Stopped(f"identity.{key} is required")
    imports = identity.get("imports") or []
    for document in imports:
        if (document.get("kind") not in IMPORT_KINDS
                or not document.get("manifest") or not document.get("origin")
                or not document.get("task") or not document.get("parent")):
            raise Stopped(f"Malformed import entry: {document}")
    if identity["policy_mode"] == "fresh":
        # XOR rule, branch A: a fresh batch imports NOTHING and owns its own
        # manifest/registry inside the profile directory.
        if identity.get("origin_frozen_batch") or imports:
            raise Stopped("fresh identity policy forbids every import and origin "
                          "receipt (fresh and frozen-continuation cannot be mixed)")
        profile_dir = path.parent.resolve()
        for key in ("manifest", "registry"):
            resolved = root_path(identity[key]).resolve()
            if not str(resolved).startswith(str(profile_dir) + os.sep):
                raise Stopped(f"fresh identity policy requires the new batch's {key} "
                              f"inside the profile directory: {resolved}")
    else:
        # XOR rule, branch B: a frozen continuation dispatches against the
        # ORIGINAL batch bytes, pinned to the origin receipt (the v88/v95/v98
        # deadlock class is a rebuilt manifest/registry mixed with imported
        # receipts - refused structurally here and proven offline by the
        # three-way equality in validate_material).
        for key in ("origin_frozen_batch", "origin_manifest_sha256",
                    "origin_registry_sha256"):
            if not identity.get(key):
                raise Stopped(f"frozen-continuation identity requires {key}")
        if (sha(root_path(identity["manifest"])) != identity["origin_manifest_sha256"]
                or sha(root_path(identity["registry"])) != identity["origin_registry_sha256"]):
            raise Stopped("frozen-continuation must reuse the ORIGINAL batch manifest/"
                          "registry bytes (a rebuilt batch can never continue a frozen "
                          "batch - the duo v88 / T092 v95 / c6x8 v98 deadlock class)")
    continuation = profile.get("continuation")
    if ("allow_transient_continuation" in profile
            and (type(profile["allow_transient_continuation"]) is not bool
                 or profile["allow_transient_continuation"]
                 and (continuation is not None or policy["judgment_grouping"] != "single"
                      or policy["max_attempts"] != 1))):
        raise Stopped("Continuation preauthorization requires an original one-shot single profile")
    if continuation is not None:
        if identity["policy_mode"] != "frozen-continuation":
            raise Stopped("continuation metadata requires frozen-continuation identity")
        if policy["judgment_grouping"] != "single":
            raise Stopped("automatic continuation is limited to single judgment grouping")
        required = (
            "schema", "origin_profile", "origin_profile_sha256",
            "origin_acceptance", "origin_acceptance_sha256",
            "source_guard", "source_guard_sha256",
            "source_dispatch", "source_dispatch_sha256",
            "retry_session", "extra_attempts",
        )
        if (not isinstance(continuation, dict)
                or continuation.get("schema") != CONTINUATION_SCHEMA
                or any(not continuation.get(key) for key in required[:-1])
                or type(continuation.get("extra_attempts")) is not int
                or continuation["extra_attempts"] != 1
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}",
                                    continuation["retry_session"])):
            raise Stopped("Malformed single-slot continuation metadata")
        for key in ("origin_profile", "origin_acceptance",
                    "source_guard", "source_dispatch"):
            candidate = root_path(continuation[key])
            if not candidate.is_file() or candidate.is_symlink():
                raise Stopped(f"Continuation source is missing or linked: {candidate}")
        for key in ("origin_profile", "origin_acceptance",
                    "source_guard", "source_dispatch"):
            candidate = root_path(continuation[key])
            digest_key = f"{key}_sha256"
            if sha(candidate) != continuation[digest_key]:
                raise Stopped(f"Continuation source changed: {candidate}")
        origin_acceptance = read(root_path(continuation["origin_acceptance"]))
        if origin_acceptance.get("accepted") is not True:
            raise Stopped("Continuation requires an accepted origin launch")
        source_guard = read(root_path(continuation["source_guard"]))
        if source_guard.get("status") != "PARTIAL_COMPLETED_WITH_FAILURES":
            raise Stopped("Continuation origin is not a partial terminal launch")
        source_profile = read(root_path(continuation["origin_profile"]))
        if source_profile.get("schema") != PROFILE_SCHEMA or source_profile.get("continuation"):
            raise Stopped("Continuation origin must be the original non-continuation profile")
    if not profile.get("parents"):
        raise Stopped("Profile declares no parents")
    seen_parents = set()
    for parent in profile["parents"]:
        task, name = parent.get("task"), parent.get("parent")
        if (not isinstance(task, str) or not task or not isinstance(name, str)
                or "/" in name
                or not isinstance(parent.get("scenarios_channels"), dict)):
            raise Stopped(f"Malformed parent entry: {task}/{name}")
        if (task, name) in seen_parents:
            raise Stopped(f"Duplicate parent entry: {task}/{name}")
        seen_parents.add((task, name))
    concurrency = profile.get("concurrency")
    if (not isinstance(concurrency, dict)
            or concurrency.get("policy") != policy["concurrency"]
            or not isinstance(concurrency.get("effective_send_gate"), int)
            or concurrency["effective_send_gate"] < 1):
        raise Stopped("concurrency.policy must equal the frozen policy concurrency and "
                      "effective_send_gate must be a positive integer")
    guard = profile.get("guard", {})
    if ("acquire_decision_timeout_s" in guard
            and not (0 < guard["acquire_decision_timeout_s"] <= 180)):
        raise Stopped("guard.acquire_decision_timeout_s exceeds the schema cap 180")
    profile["_path"] = str(path)
    profile["_dir"] = str(path.parent)
    return derive_profile(profile)


# ------------------------------------------------------- frozen plan topology

def registry_row(profile, parent):
    task, name = parent["task"], parent["parent"]
    for row in read(root_path(profile["identity"]["registry"]))["candidates"]:
        if row["task_id"] == task and row["parent_id"] == name:
            return row
    raise Stopped(f"No registry candidate for {task}/{name}")


def planned_jobs(profile, parent):
    """(slot_name, scenario_id) per the frozen registry candidate plan: every
    scenario x atomic_check pair expands to TWO independent repeat slots
    (r1, r2) - the T012 v86/v87 slot-file lesson mechanized."""
    row = registry_row(profile, parent)
    plan = read(row["plan_path"])
    jobs, index = [], 0
    for scenario in plan["scenarios"]:
        for _binding in scenario.get("atomic_checks") or []:
            index += 1
            for repeat in (1, 2):
                jobs.append((f"{index:04d}-r{repeat}", scenario["id"]))
    return jobs


def planned_adaptive(profile, parent):
    row = registry_row(profile, parent)
    plan = read(row["plan_path"])
    return {scenario["id"]: scenario["adaptive_policy"]["max_decisions"]
            for scenario in plan["scenarios"]
            if scenario.get("acquisition_mode") == "adaptive"}


def planned_bindings(profile, parent):
    """Per-slot frozen identity (slot stem -> scenario/atom/case/repeat) from
    the registry candidate plan - the layer the trigger gate pre-writes and
    the grouped envelope verifies against. Same enumeration order as
    planned_jobs (scenarios x atomic_checks x 2)."""
    row = registry_row(profile, parent)
    plan = read(row["plan_path"])
    bindings, index = {}, 0
    for scenario in plan["scenarios"]:
        for binding in scenario.get("atomic_checks") or []:
            index += 1
            for repeat in (1, 2):
                bindings[f"{index:04d}-r{repeat}"] = {
                    "scenario_id": scenario["id"],
                    "atom_id": binding.get("atom_id"),
                    "case_id": binding.get("case_id"),
                    "repeat": repeat,
                }
    return bindings


def derived_send_whitelist(profile, parent):
    """Allowed judgment sends = every planned slot minus the imported slots,
    each dispatched as attempt a1 (one-shot; retry sessions are a deliberate
    non-goal of the baseline - see README). Anti-resend, component 7."""
    imported = set(parent.get("imported_slots") or [])
    planned = {slot for slot, _scenario in planned_jobs(profile, parent)}
    if not imported <= planned:
        raise Stopped(f"{parent['task']}/{parent['parent']}: imported slots outside the "
                      f"frozen plan: {sorted(imported - planned)}")
    continuation = profile.get("continuation")
    if continuation is None:
        if parent.get("continuation_fresh_slots") or parent.get("continuation_retry_slots"):
            raise Stopped(f"{parent['task']}/{parent['parent']}: continuation slot lists "
                          "require continuation metadata")
        return {f"judgment-{slot}-a1" for slot in planned - imported}
    fresh = set(parent.get("continuation_fresh_slots") or [])
    retry = set(parent.get("continuation_retry_slots") or [])
    if fresh & retry or imported & (fresh | retry) or planned - imported != fresh | retry:
        raise Stopped(f"{parent['task']}/{parent['parent']}: continuation slot "
                      "authorization does not cover exactly the unimported plan")
    return ({f"judgment-{slot}-a1" for slot in fresh}
            | {f"judgment-{slot}-a2" for slot in retry})


def derive_profile(profile) -> dict:
    """Pure derivation (no driver, no actor): attaches to every parent the
    planned slot set, the send whitelist, the frozen acquire timeout and the
    import-stage flags, and recomputes the budget totals. This is the layer
    the guard and the negative tests exercise directly."""
    identity = profile["identity"]
    parents_by_key = {}
    for document in identity.get("imports") or []:
        parents_by_key.setdefault(f"{document['task']}/{document['parent']}", []).append(document)
    totals = {"fresh_review": 0, "judgment_sends": 0, "adaptive": 0, "slots": 0,
              "rejudge_sends": 0}
    for parent in profile["parents"]:
        key = f"{parent['task']}/{parent['parent']}"
        imports_here = parents_by_key.get(key, [])
        if len({d["parent"] for d in imports_here}) != len(imports_here) and imports_here:
            raise Stopped(f"{key}: at most one import per parent")
        jobs = planned_jobs(profile, parent)
        names = {slot for slot, _scenario in jobs}
        atom_cases = len(jobs) // 2
        if len(jobs) % 2 or len(names) != atom_cases * 2:
            raise Stopped(f"{key}: planned slot derivation is not scenarios x atomic_checks "
                          f"x 2 ({len(jobs)} jobs, {len(names)} names) - the T012 duo v86 "
                          f"slot-file miscount class")
        row = registry_row(profile, parent)
        plan = read(row["plan_path"])
        scenarios = plan["scenarios"]
        if {s["id"] for s in scenarios} != set(parent["scenarios_channels"]):
            raise Stopped(f"{key}: profile scenario map drifted from the frozen plan")
        if sum(len(s.get("atomic_checks") or []) for s in scenarios) != atom_cases:
            raise Stopped(f"{key}: atom-case count drifted from the frozen plan")
        adaptive = planned_adaptive(profile, parent)
        acquire_timeout = None
        if adaptive:
            timeouts = {s["adaptive_policy"]["decision_timeout_s"] for s in scenarios
                        if s.get("acquisition_mode") == "adaptive"}
            if len(timeouts) != 1:
                raise Stopped(f"{key}: the differentiated guard requires a UNIFORM frozen "
                              f"decision_timeout_s (found {sorted(timeouts)})")
            acquire_timeout = next(iter(timeouts))
            pinned = profile.get("guard", {}).get("acquire_decision_timeout_s")
            if pinned is not None and pinned != acquire_timeout:
                raise Stopped(f"{key}: guard.acquire_decision_timeout_s does not equal the "
                              f"frozen candidate's uniform decision_timeout_s")
            if acquire_timeout >= profile["policy"]["timeout_seconds"] or acquire_timeout > 180:
                raise Stopped(f"{key}: decision_timeout_s must sit below the transport "
                              f"timeout and within the schema cap 180")
        whitelist = derived_send_whitelist(profile, parent)
        pinned_whitelist = profile.get("guard", {}).get("judgment_send_whitelist")
        grouping = profile["policy"]["judgment_grouping"]
        if grouping == "grouped" and pinned_whitelist is not None:
            raise Stopped(f"{key}: grouped mode cannot pin an exact judgment send "
                          f"whitelist - the frozen driver derives the compatibility "
                          f"groups (judgment-<group>-rN-a1); pin the budget instead")
        if pinned_whitelist is not None and sorted(pinned_whitelist) != sorted(whitelist):
            raise Stopped(f"{key}: pinned judgment send whitelist does not equal the "
                          f"derivation (planned minus imported, a1 only)")
        if parent.get("imported_slots") and not imports_here:
            raise Stopped(f"{key}: imported slots require an import manifest")
        review_imported = bool(imports_here)
        capture_imported = any(d["kind"] == "evidence" for d in imports_here)
        fresh_review = parent.get("fresh_review_calls", 0)
        if review_imported and fresh_review != 0:
            raise Stopped(f"{key}: an imported review forbids fresh review calls "
                          "(import and dispatch cannot be mixed for the same stage)")
        if capture_imported and parent.get("imported_slots") is None:
            raise Stopped(f"{key}: an evidence import must declare its imported slots")
        bindings = planned_bindings(profile, parent)
        if set(bindings) != names:
            raise Stopped(f"{key}: per-slot binding derivation drifted from the planned "
                          f"slot names (the trigger gate and the grouped envelope share "
                          f"this enumeration)")
        parent["_slots"] = sorted(names)
        parent["_whitelist"] = sorted(whitelist)
        continuation = profile.get("continuation")
        if continuation is not None:
            fresh_slots = set(parent.get("continuation_fresh_slots") or [])
            retry_slots = set(parent.get("continuation_retry_slots") or [])
            parent["_authorized_calls"] = {
                **{stem: f"judgment-{stem}-a1" for stem in fresh_slots},
                **{stem: f"judgment-{stem}-a2" for stem in retry_slots},
            }
        else:
            parent["_authorized_calls"] = {
                stem: f"judgment-{stem}-a1"
                for stem in names - set(parent.get("imported_slots") or [])
            }
        parent["_acquire_timeout"] = acquire_timeout
        parent["_review_imported"] = review_imported
        parent["_capture_imported"] = capture_imported
        # Trigger-gate inputs: the frozen plan's action sequence per scenario
        # (adaptive scenarios plan none - their trace is a non-empty decided
        # trajectory) plus the per-slot identity and the per-scenario case set
        # (the grouped envelope's membership check).
        parent["_plan_triggers"] = {
            scenario["id"]: {"actions": scenario.get("actions") or [],
                             "acquisition_mode": scenario.get("acquisition_mode")}
            for scenario in scenarios}
        parent["_slot_bindings"] = bindings
        parent["_scenario_bindings"] = {
            scenario["id"]: sorted((binding.get("atom_id"), binding.get("case_id"))
                                   for binding in scenario.get("atomic_checks") or [])
            for scenario in scenarios}
        # Grouped send envelope: fresh sends are group calls bounded by the
        # planned fresh slot count (worst case every case its own group), and
        # the re-judge allowance is one scheduled single per fresh slot.
        parent["_rejudge_allowance"] = len(whitelist) if grouping == "grouped" else 0
        totals["fresh_review"] += fresh_review
        totals["judgment_sends"] += len(whitelist)
        totals["adaptive"] += 0 if continuation is not None else sum(adaptive.values())
        totals["slots"] += len(names)
        totals["rejudge_sends"] += parent["_rejudge_allowance"]
    budget = profile.get("budget", {})
    if budget:
        derived_total = (totals["fresh_review"] + totals["judgment_sends"]
                         + totals["adaptive"] + totals["rejudge_sends"])
        if (budget.get("judgment_calls") not in (None, totals["judgment_sends"])
                or budget.get("fresh_review_calls") not in (None, totals["fresh_review"])
                or budget.get("slot_files") not in (None, totals["slots"])
                or budget.get("adaptive_decision_ceiling") not in (None, totals["adaptive"])
                or budget.get("rejudge_calls") not in (None, totals["rejudge_sends"])
                or budget.get("total_model_call_hard_ceiling") not in (None, derived_total)):
            raise Stopped("Profile budget does not equal the derivation "
                          "(fresh reviews + judgment sends + re-judge allowance "
                          "+ adaptive ceiling)")
    profile["_totals"] = totals
    return profile


# ------------------------------------------------------------------- pins

def profile_pins(profile) -> dict:
    """The sha pin set: the profile itself + declared pins + identity-critical
    files. A null expectation is filled on the first --check and refused on
    drift afterwards (the T092 v97 PINNED pattern)."""
    pins = {}
    for relative, digest in (profile.get("pinned") or {}).items():
        pins[root_path(relative)] = digest
    for key in ("manifest", "registry"):
        pins[root_path(profile["identity"][key])] = None
    for document in profile["identity"].get("imports") or []:
        pins[root_path(document["manifest"])] = None
    if profile.get("continuation") is not None:
        for key in ("origin_profile", "origin_acceptance", "source_guard", "source_dispatch"):
            pins[root_path(profile["continuation"][key])] = profile["continuation"][f"{key}_sha256"]
    pins[Path(profile["_path"])] = None
    return pins


def fill_pins(pins) -> dict:
    filled = dict(pins)
    for path, digest in filled.items():
        if digest is None:
            if not path.is_file():
                raise Stopped(f"Pinned preparation file is missing: {path.name}")
            filled[path] = sha(path)
    return filled


def verify_pins(pins) -> None:
    for path, digest in pins.items():
        if not path.is_file() or sha(path) != digest:
            raise Stopped(f"Pinned preparation changed: {path.name}")


# -------------------------------------------------------------- frozen runner

def load_runner():
    sys.path[:0] = [str(ACTOR), str(ACTOR / "scripts"), str(ACTOR / "runtime_module"),
                    str(ACTOR / "authoring_module")]
    driver = importlib.import_module("scripts.run_artifact_validation")
    full = importlib.import_module("scripts.run_full_task_evaluation")
    scene = importlib.import_module("app.services.scene_harness")
    for module in (driver, full, scene):
        if not Path(module.__file__).resolve().is_relative_to(ACTOR.resolve()):
            raise Stopped("Non-frozen runner module already loaded")
    return driver, full, scene


# ------------------------------------------------------------------- gate

def channel_report(work: Path, parent):
    """Generic T151-style pre-judgment evidence-channel gate: the capture (or
    the imported capture bytes) must hold every contract-required channel for
    every scenario of the parent. [precedent: GLM next3 v90 channel_report;
    game-specific deepenings like channel_gate_v97.py remain an extension
    point documented in the README]"""
    runtime_path = work / "runtime.json"
    if not runtime_path.is_file():
        return None, "capture runtime.json is missing"
    rows = read(runtime_path)
    by_id = {row.get("id"): row for row in rows} if isinstance(rows, list) else {}
    problems, report = [], {}
    for scenario, required in parent["scenarios_channels"].items():
        required = set(required)
        row = by_id.get(scenario)
        if row is None:
            problems.append(f"{scenario}: no capture row")
            continue
        events = row.get("events") or []
        has_state = any(event.get("state") not in (None, {}, [], "") for event in events)
        has_native_events = any(
            isinstance(event.get("state"), dict)
            and any(isinstance(event["state"].get(k), list) and event["state"][k]
                    for k in ("events", "native_history"))
            for event in events)
        has_image = any(event.get("screenshot") for event in events)
        present = set()
        if has_state:
            present.add("state")
        if has_native_events:
            present.add("event")
        if has_image:
            present.add("image")
        if row.get("acquisition_mode") == "source" or row.get("capture_status") == "source_only":
            present.add("source")
        missing = required - present
        report[scenario] = {"required": sorted(required), "present": sorted(present)}
        if missing:
            problems.append(f"{scenario}: missing channels {sorted(missing)}")
    if problems:
        return None, "; ".join(problems)
    return report, None


# ------------------------------------------------------------- trigger gate

def _action_identity(action):
    """Normalized identity of one planned/native input action for coverage
    matching. The frozen plan pins JSON floats (x: 640.0) while the runtime
    trajectory records ints (x: 640); numbers therefore compare as floats and
    None fields (until_js) are ignored."""
    if not isinstance(action, dict) or not isinstance(action.get("kind"), str) or not action["kind"]:
        return None
    identity = {}
    for key, value in action.items():
        if key == "kind" or value is None:
            continue
        if isinstance(value, bool):
            identity[key] = value
        elif isinstance(value, (int, float)):
            identity[key] = float(value)
        else:
            identity[key] = value
    return action["kind"], tuple(sorted(identity.items()))


def _actions_cover(planned_actions, runtime_actions, *, adaptive=False):
    """The runtime trajectory must carry the plan's action sequence as an
    in-order subsequence: extra native inputs (adaptive decisions, reloads)
    may interleave, but every planned input must have happened, in order. An
    adaptive scenario plans no actions (the acquisition decides them); its
    trigger trace is instead a non-empty actually-decided trajectory."""
    if adaptive:
        return isinstance(runtime_actions, list) and len(runtime_actions) > 0
    trajectory = [_action_identity(entry.get("action")) if isinstance(entry, dict) else None
                  for entry in (runtime_actions or [])]
    cursor = 0
    for planned in planned_actions or []:
        wanted = _action_identity(planned)
        if wanted is None:
            return False
        while cursor < len(trajectory) and trajectory[cursor] != wanted:
            cursor += 1
        if cursor >= len(trajectory):
            return False
        cursor += 1
    return True


def _ready_snapshot(preparation):
    """ready_js achievement snapshot. The harness sets preparation.validated
    =True only after ready_js evaluated true - the publication-wait loop may
    legitimately move initial_result from false to true (real v97 offline
    runs show both) - and archives the readiness snapshot beside it. A failed
    readiness keeps validated absent/false and a preparation_failure marker."""
    return (isinstance(preparation, dict)
            and preparation.get("validated") is True
            and isinstance(preparation.get("readiness"), dict)
            and bool(preparation["readiness"]))


def _observe_projection_nonempty(row):
    """The observe projection (observe_js events / sample_observe_js samples)
    must have produced at least one non-empty record - a scenario whose live
    state was never projected has no trigger trace to judge."""
    events = row.get("events") or []
    if any(isinstance(event, dict) and event.get("state") not in (None, {}, [], "")
           for event in events):
        return True
    samples = row.get("samples") or []
    return any(isinstance(sample, dict) and sample.get("state") not in (None, {}, [], "")
               for sample in samples)


def trigger_report(work: Path, parent):
    """Component 9 - the pre-judgment TRIGGER gate, channel_report's sibling:
    for every scenario of the parent, the captured (or imported) runtime
    evidence must show trigger traces - (1) the runtime actions trajectory
    covers the plan's action sequence (adaptive: a non-empty decided
    trajectory), (2) a ready_js achievement snapshot, (3) a non-empty observe
    projection. Source-evidenced rows never carry a live trigger trace and
    pass by their source proof (channel-gate parity). Returns (report,
    problems): report maps scenario -> evidence summary for the launch-state
    audit; problems maps scenario -> reason for every scenario WITHOUT
    trigger traces (None when every scenario triggered). Zero API, purely
    local, never stops anything by itself."""
    scenarios = parent["scenarios_channels"]
    runtime_path = work / "runtime.json"
    if not runtime_path.is_file():
        return None, {scenario: "capture runtime.json is missing"
                      for scenario in scenarios}
    rows = read(runtime_path)
    by_id = {row.get("id"): row for row in rows} if isinstance(rows, list) else {}
    triggers = parent.get("_plan_triggers") or {}
    problems, report = {}, {}
    for scenario in scenarios:
        row = by_id.get(scenario)
        if row is None:
            problems[scenario] = "no capture row"
            report[scenario] = {"capture_row": False}
            continue
        if (row.get("acquisition_mode") == "source"
                or row.get("capture_status") == "source_only"):
            report[scenario] = {"source_evidenced": True}
            continue
        planned = triggers.get(scenario)
        if planned is None:
            problems[scenario] = "frozen plan triggers unavailable"
            report[scenario] = {"plan_available": False}
            continue
        evidence = {
            "actions_covered": _actions_cover(
                planned.get("actions"), row.get("actions"),
                adaptive=planned.get("acquisition_mode") == "adaptive"),
            "ready_snapshot": _ready_snapshot(row.get("preparation")),
            "observe_projection": _observe_projection_nonempty(row),
        }
        report[scenario] = evidence
        missing = sorted(check for check, passed in evidence.items() if not passed)
        if missing:
            problems[scenario] = "missing trigger traces: " + ", ".join(missing)
    return report, (problems or None)


def verified_partial_group(response, validation, scope):
    """Bind a rejected group's individually accepted checks to the original reply."""
    def case(row):
        return tuple(row[field] for field in ("scenario_id", "atom_id", "case_id"))

    try:
        table = validation["normalized"]
        requested = [tuple(row) for row in table["case_keys"]]
        missing = [tuple(row) for row in table["missing"]]
        accepted = {case(row): row for row in table["accepted"]}
        if (validation["valid"] is not False
                or table["schema"] != "atomic-judge-batch-validation/v1"
                or table["valid"] is not False or not table["errors"]
                or len(requested) != len(scope) or set(requested) != scope
                or len(accepted) != len(table["accepted"]) or not accepted.keys() <= scope
                or len(missing) != len(set(missing)) or set(missing) != scope - accepted.keys()
                or response.get("valid") is not True or not isinstance(response["scenarios"], list)):
            raise ValueError("invalid partial group validation table")
        for member, row in accepted.items():
            scenarios = [value for value in response["scenarios"]
                         if isinstance(value, dict) and value.get("id") == member[0]]
            if len(scenarios) != 1:
                raise ValueError("partial group changed its accepted scenario")
            matches = [check for check in scenarios[0]["checks"] if isinstance(check, dict)
                       and (check.get("atom_id"), check.get("case_id")) == member[1:]]
            if (len(matches) != 1 or {**matches[0], "scenario_id": member[0]} != row
                    or row["status"] not in ("PASS", "FAIL", "UNKNOWN")):
                raise ValueError("partial group changed its accepted check")
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("invalid partial group validation table") from error
    return {member: row["status"] for member, row in accepted.items()}, set(missing)


def plan_rejudge_slots(slot_records):
    """Pure derivation of the grouped-mode re-judge schedule (component 10):
    after the grouped responses are parsed, every case slot whose own verdict
    is UNKNOWN - or whose accepted group (batch_attempt) contains a FAIL -
    is scheduled ONE single re-judge send, judgment-<slot>-a2. Unscheduled:
    incomplete slots (never sent / driver-side drops), which stay the
    trigger-gate/preflight contracts. Returns {slot stem: {send, reason}}."""
    by_group = {}
    for record in slot_records:
        group = record.get("batch_attempt")
        if group:
            by_group.setdefault(group, []).append(record)
    failing = {group for group, members in by_group.items()
               if any(member.get("verdict") == "FAIL" for member in members)}
    plan = {}
    for record in slot_records:
        stem = record.get("_stem") or record.get("slot")
        if (not isinstance(stem, str)
                or not re.fullmatch(r"\d{4}-r[12]", stem)
                or not record.get("judgment_completed")
                or record.get("preflight_error")):
            continue
        verdict = record.get("verdict")
        group = record.get("batch_attempt")
        if verdict == "UNKNOWN":
            reason = "unknown_verdict"
        elif group and group in failing:
            reason = "group_contains_fail"
        else:
            continue
        plan[stem] = {"send": f"judgment-{stem}-a2", "reason": reason}
    return plan


# ---------------------------------------------------------------- imports

def import_body(profile, document) -> dict:
    return read(root_path(document["manifest"]))


def verify_import(profile, document):
    """Read-only sha-bound verification of one import manifest against its
    origin tree (the T092 v97 verify_v94_review_import / v90
    verify_v89_t023_evidence pattern, unified): every included file must match
    its pin, the origin tree must equal include | excluded, a review-kind
    import must not carry capture-side state, and the origin's frozen-parent
    identity must bind the SAME batch the launcher dispatches (the v88/v95/v98
    deadlock guard)."""
    key = f"{document['task']}/{document['parent']}"
    origin = root_path(document["origin"])
    body = import_body(profile, document)
    include = body.get("include")
    if not isinstance(include, dict) or not include:
        raise Stopped(f"Import manifest has no include set ({key})")
    # Batch binding FIRST - the cheapest and most fundamental refusal: an
    # origin whose frozen-parent identity pins a different batch manifest can
    # only deadlock at the driver's "Frozen parent changed" check.
    frozen_parent = origin / "frozen-parent.json"
    if frozen_parent.is_file():
        batch_manifest = read(frozen_parent).get("batch", {}).get("manifest_sha256")
        if (profile["identity"]["policy_mode"] == "frozen-continuation"
                and batch_manifest is not None
                and batch_manifest != profile["identity"]["origin_manifest_sha256"]):
            raise Stopped(f"Import origin ({key}) does not bind the reused frozen batch "
                          "(its frozen-parent identity pins a different manifest) - "
                          "importing it can only deadlock at 'Frozen parent changed'")
    for name, digest in include.items():
        source = origin / name
        if not source.is_file() or source.is_symlink() or sha(source) != digest:
            raise Stopped(f"Import evidence changed or is missing ({key}): {name}")
    excluded = set(body.get("excluded_capture_state")
                   or body.get("regenerated_exclusions") or [])
    present = {p.relative_to(origin).as_posix()
               for p in origin.rglob("*")
               if p.is_file() and p.name != ".evaluation.lock"}
    if present != set(include) | excluded:
        raise Stopped(f"Import origin tree gained or lost files against its manifest ({key})")
    if document["kind"] == "review":
        for forbidden in FORBIDDEN_REVIEW_IMPORT_ENTRIES:
            if any(name == forbidden or name.startswith(forbidden + "/")
                   for name in include):
                raise Stopped(f"Review-kind import must not carry capture-side "
                              f"state ({key}): {forbidden}")
    return body


def materialize_import(profile, document, work: Path):
    """Copy the pinned import bytes into the new output parent. Review-kind:
    everything capture-side stays excluded so the capture runs fresh (T092
    v97 materialize_review). Evidence-kind: the completed parent subtree
    imports verbatim (v90 materialize_t023)."""
    if work.exists():
        raise Stopped("Parent work directory already exists; refusing to overwrite")
    body = import_body(profile, document)
    origin = root_path(document["origin"])
    for name in sorted(body["include"]):
        source, target = origin / name, work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        os.chmod(target, stat.S_IMODE(source.stat().st_mode))
        if sha(target) != body["include"][name]:
            raise Stopped(f"Imported file is not byte-identical: {name}")
    if document["kind"] == "review":
        for forbidden in FORBIDDEN_REVIEW_IMPORT_ENTRIES:
            if (work / forbidden).exists():
                raise Stopped(f"Imported work directory must not carry {forbidden}")


def verify_imported_unchanged(profile, document, work: Path):
    """After the run, every immutable imported byte must equal its pin. Slot
    files the driver legitimately rewrites for an authorized recovery send are
    excluded by the manifest's mutable set (v89 semantics: v83's blanket check
    never executed; v90 pins the corrected exclusion)."""
    body = import_body(profile, document)
    mutable = set(body.get("mutable_unfinished_slot_files") or [])
    for name, digest in body["include"].items():
        if name in mutable:
            continue
        if sha(work / name) != digest:
            raise Stopped(f"Imported evidence changed during the run: {name}")


# ---------------------------------------------------------------- validation

def recompute_batch_identity(profile, driver, scratch: Path) -> Path:
    """The v89 three-way equality proof, offline: a prepare-only driver run
    over the profile batch recomputes frozen-batch.json with ZERO model calls
    and zero credentials. Must be called OUTSIDE any event loop.
    [precedent: GLM c6x8 v99 prepare-only byte-identity proof]"""
    scratch.mkdir(parents=True, exist_ok=True)
    asyncio.run(driver.run(root_path(profile["identity"]["manifest"]), scratch,
                           prepare_only=True,
                           prebuilt_candidates=root_path(profile["identity"]["registry"])))
    receipt = scratch / "frozen-batch.json"
    if not receipt.is_file():
        raise Stopped("prepare-only recompute produced no frozen-batch identity")
    preflight = read(scratch / "preflight.json")
    if preflight.get("model_calls") != 0 or preflight.get("status") != "PREPARED":
        raise Stopped("prepare-only recompute was not a zero-call PREPARED run")
    return receipt


def validate_material(profile, *, scratch_root=None):
    """Full offline validation. Zero model calls, zero credentials. Fills the
    pin cache (profile['_pins']) and returns (driver, full, scene)."""
    if profile.get("continuation") is not None:
        path = HERE.parent / "optimization-batch-orchestrator-v1" / "launch_continuation.py"
        spec = importlib.util.spec_from_file_location("launch_continuation_preflight", path)
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        source = root_path(profile["continuation"]["origin_profile"])
        planned = recovery.from_origin(ROOT.resolve(), source, Path(__file__))
        profile_path = Path(profile["_path"]).absolute()
        recovery.verify_planned(profile_path, read(profile_path), planned, read=read)
    pins = fill_pins(profile_pins(profile))
    verify_pins(pins)
    profile["_pins"] = pins
    manifest = read(root_path(profile["identity"]["manifest"]))
    policy = profile["policy"]
    manifest_policy = manifest["policy"]
    # The profile spells the grouping mode in launcher vocabulary; the frozen
    # manifest carries the driver's own ("scene" == grouped). Everything else
    # must match field-for-field.
    if (manifest_policy.get("judgment_grouping") != DRIVER_GROUPING[policy["judgment_grouping"]]
            or {key: value for key, value in manifest_policy.items()
                if key != "judgment_grouping"}
            != {key: value for key, value in policy.items()
                if key != "judgment_grouping"}):
        raise Stopped("Manifest policy does not equal the profile's frozen policy")
    for document in profile["identity"].get("imports") or []:
        verify_import(profile, document)
    driver, full, scene = load_runner()
    if profile.get("continuation") is not None:
        for parent, document in zip(profile["parents"], profile["identity"]["imports"], strict=True):
            work = root_path(document["origin"])
            driver.verify_capture_receipt(work, read(work / "capture-completed.json"))
            driver.acquisition_history(work)
            review_identity, parsed, *_ = driver.stage_history(work, "review")
            if parsed != read(work / "review.json") or review_identity["policy"] != manifest_policy:
                raise Stopped(f"{work}: original independent review did not replay")
            for stem in parent["imported_slots"]:
                response, validation = full.retained_judgment(work, f"judgment-{stem}-a1")
                if response is None or validation is None or validation.get("valid") is not True:
                    raise Stopped(f"{work}: retained judgment {stem} did not replay")
            for stem in parent["continuation_retry_slots"]:
                call = f"judgment-{stem}-a1"
                process = read(work / f"{call}-process.json")
                if full.verify_invocation(work / process["invocation"], require_completed=False)["process"] != process:
                    raise Stopped(f"{work}: original failure {call} did not replay")
    scratch = Path(scratch_root or tempfile.mkdtemp(prefix="launcher-baseline-preflight-"))
    try:
        receipt = recompute_batch_identity(profile, driver, scratch)
        if profile["identity"]["policy_mode"] == "frozen-continuation":
            origin_receipt = root_path(profile["identity"]["origin_frozen_batch"])
            if not origin_receipt.is_file():
                raise Stopped("Origin frozen-batch receipt is missing")
            if sha(receipt) != sha(origin_receipt):
                raise Stopped("prepare-only identity recompute does NOT equal the origin "
                              "frozen-batch receipt - the frozen actor or batch drifted; "
                              "a frozen continuation would deadlock at 'Frozen batch/parent "
                              "changed' (the v88/v95/v98 class)")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return driver, full, scene


# ----------------------------------------------------------------- acceptance

def expected_acceptance(profile) -> dict:
    """Acceptance expectation computed from the LIVE material pins: every sha
    is a filled 64-hex digest (component 3 - synchronized generation; a
    not-yet-built manifest can never produce a sha=None acceptance)."""
    pins = profile.get("_pins") or fill_pins(profile_pins(profile))
    manifest_path = root_path(profile["identity"]["manifest"])
    registry_path = root_path(profile["identity"]["registry"])
    for label, path in (("manifest", manifest_path), ("registry", registry_path)):
        if not HEX64.fullmatch(pins.get(path) or ""):
            raise Stopped(f"Acceptance requires a built, pinned {label} "
                          f"(sha={pins.get(path)!r}; the T012 duo v85 sha=None class "
                          f"is refused)")
    identity = profile["identity"]
    totals = profile["_totals"]
    limits = {
        "fresh_review_calls": totals["fresh_review"],
        "judgment_calls": totals["judgment_sends"],
        "adaptive_decision_ceiling": totals["adaptive"],
        "slot_files": totals["slots"],
        "total_model_call_hard_ceiling": (totals["fresh_review"]
                                          + totals["judgment_sends"]
                                          + totals["adaptive"]
                                          + totals["rejudge_sends"]),
        "timeout_seconds_review_judgment": profile["policy"]["timeout_seconds"],
        "judgment_concurrency_policy": profile["concurrency"]["policy"],
        "effective_send_gate": profile["concurrency"]["effective_send_gate"],
        "judgments_per_case": 2,
    }
    grouped = profile["policy"]["judgment_grouping"] == "grouped"
    if grouped:
        limits["judgment_grouping"] = "grouped"
        limits["rejudge_call_allowance"] = totals["rejudge_sends"]
    acquire_timeouts = {p["_acquire_timeout"] for p in profile["parents"]
                        if p.get("_acquire_timeout") is not None}
    if len(acquire_timeouts) > 1:
        raise Stopped("A batch must share one uniform acquire decision timeout")
    if acquire_timeouts:
        limits["acquire_decision_timeout_s"] = next(iter(acquire_timeouts))
    document = {
        "schema": ACCEPTANCE_SCHEMA,
        "accepted": True, "accepted_by": "MAIN",
        "extension_id": profile["extension_id"],
        "identity_policy": identity["policy_mode"],
        "launcher_template_sha256": sha(__file__),
        "profile_sha256": pins[Path(profile["_path"])],
        "manifest": str(manifest_path), "manifest_sha256": pins[manifest_path],
        "registry": str(registry_path), "registry_sha256": pins[registry_path],
        "formal_output": str(ROOT / profile["output_name"]),
        "judgment_send_whitelist": {
            f"{p['task']}/{p['parent']}":
                ({"group_send_envelope": len(p["_whitelist"]),
                  "group_send_form": "judgment-<group>-rN-a1 (one-shot a1)",
                  "rejudge_allowance": p["_rejudge_allowance"]}
                 if grouped else p["_whitelist"])
            for p in profile["parents"]},
        "limits": limits,
        "history_not_refunded": True,
        "implicit_resume_or_retry": False,
        "failure_scope": "acquisition_review_capture_or_host_error_not_valid_game_verdict",
    }
    if profile.get("allow_transient_continuation") is True:
        document["continuation_policy"] = {
            "max_launches": 1,
            "max_extra_attempts": 1,
            "max_judgment_calls": totals["judgment_sends"],
            "eligible_failures": ["service", "rate_limit"],
        }
    if identity["policy_mode"] == "frozen-continuation":
        document["reused_frozen_batch"] = {
            "manifest": str(manifest_path), "registry": str(registry_path),
            "origin_frozen_batch": str(root_path(identity["origin_frozen_batch"])),
            "origin_frozen_batch_sha256": pins[root_path(identity["origin_frozen_batch"])],
            "three_way_equality": "prepare-only recompute == origin receipt (v89 pattern)",
        }
    document["imports"] = [
        {"manifest": str(root_path(d["manifest"])),
         "manifest_sha256": pins[root_path(d["manifest"])],
         "origin": str(root_path(d["origin"])),
         "parent": f"{d['task']}/{d['parent']}", "kind": d["kind"]}
        for d in identity.get("imports") or []]
    if profile.get("continuation") is not None:
        document["continuation"] = profile["continuation"]
        if profile["continuation"].get("origin_preauthorized") is True:
            document["accepted_by"] = "ORIGIN_PREAUTHORIZATION"
    return document


def validate_acceptance(profile, acceptance_path) -> dict:
    """The acceptance record must live in the profile directory, carry no
    sha=None field anywhere (T012 duo v85 class) and be byte-semantically
    equal to the freshly recomputed expectation (GLM duo v87 F2 stale-template
    class)."""
    acceptance_path = Path(acceptance_path)
    if (acceptance_path.is_symlink()
            or acceptance_path.resolve()
            != (Path(profile["_dir"]) / "main-acceptance.json").resolve()):
        raise Stopped("Only this profile's new main-acceptance.json may be read")
    document = json.loads(acceptance_path.read_bytes())

    def walk(node, trail=""):
        if isinstance(node, dict):
            for key, value in node.items():
                if key.endswith("_sha256") and not (
                        isinstance(value, str) and HEX64.fullmatch(value)):
                    raise Stopped(f"Acceptance field {trail}{key} is not a pinned 64-hex "
                                  f"digest (got {value!r}) - regenerate the template AFTER "
                                  f"the materials exist (T012 duo v85 sha=None class)")
                walk(value, f"{trail}{key}.")
        elif isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f"{trail}{index}.")

    walk(document)
    if (json.dumps(document, sort_keys=True, allow_nan=False)
            != json.dumps(expected_acceptance(profile), sort_keys=True, allow_nan=False)):
        raise Stopped("MAIN acceptance does not match the launcher, material and allowance "
                      "expectation - the template is stale or hand-edited "
                      "(GLM duo v87 F2 class); rerun --write-acceptance-template")
    return document


# --------------------------------------------------------------------- guard

class Guard:
    """Live one-shot guard. Components 1 (per-call-type condition), 5 (send
    gate semaphore), 6 (latch) and 7 (anti-resend) live here."""

    def __init__(self, profile, *, state_dir=None, output_root=None):
        self.profile = profile
        self.state_dir = Path(state_dir or profile["_dir"])
        # The guard is bounded to exactly one output root. launch() always
        # passes the formal ROOT/<output_name>; the REAL-PATH test template
        # (test_realpath_template.py) constructs the same live guard over its
        # sandbox root - the identical class the v96/v97 realpath tests
        # proved catches the blind-guard and identity classes pre-launch.
        self.output_root = Path(output_root or ROOT / profile["output_name"])
        self.send_gate = asyncio.Semaphore(
            profile["concurrency"]["effective_send_gate"])
        self.gate_in_flight = 0
        self.gate_max_in_flight = 0
        parents = {}
        for parent in profile["parents"]:
            key = f"{parent['task']}/{parent['parent']}"
            parents[key] = {
                "task": parent["task"], "parent": parent["parent"],
                "stage": "judgment" if parent["_capture_imported"]
                         else ("capture" if parent["_review_imported"] else "review"),
                "review_done": parent["_review_imported"],
                "review_imported": parent["_review_imported"],
                "capture_done": parent["_capture_imported"],
                "capture_imported": parent["_capture_imported"],
                "channel_gate": None, "channel_report": None,
                "trigger_report": None, "trigger_problems": {},
                "not_triggered": [], "not_triggered_slots": [],
                "judgment_groups": None, "rejudge_slots": {},
                "judgment_slots": [], "adaptive_calls": {}, "failed": None,
            }
        self.state = {
            "schema": GUARD_STATE_SCHEMA, "extension_id": profile["extension_id"],
            "identity_policy": profile["identity"]["policy_mode"],
            "launcher_template_sha256": sha(__file__), "status": "RESERVED_NO_REFUND",
            "effective_send_gate": profile["concurrency"]["effective_send_gate"],
            "parents": parents, "call_ledger": [], "first_failure": None,
            # Per-parent skip ledgers (call_ledger-shaped audit trails,
            # component 6 self-heal): one row per parent per failure family -
            # review rejections, capture/channel deaths, judgment infra
            # outages. Post-run accounting and the PARTIAL_COMPLETED_WITH_
            # FAILURES terminal state read these.
            "review_rejections": [], "capture_failures": [],
            "judgment_failures": [],
        }
        write(self.state_dir / "launch-claim.json", self.state, exclusive=True)

    # -- latch ------------------------------------------------------------
    def save(self):
        self.state["send_gate_max_in_flight"] = self.gate_max_in_flight
        write(self.state_dir / "launch-state.json", self.state)

    def stop(self, reason):
        if self.state["first_failure"] is None:
            self.state["first_failure"] = reason
        self.state["status"] = "STOPPED_NO_REFUND"
        self.save()

    def require(self, condition, reason):
        if not condition:
            self.stop(reason)
            raise Stopped(reason)

    # -- terminal state (component 6) --------------------------------------
    def finalize_terminal_status(self):
        """The post-run terminal state, decided only after EVERY per-parent
        verification has passed (launch() calls this last): zero per-parent
        failures -> COMPLETED_NO_RELAUNCH; any review rejection / capture
        death / judgment infra outage -> PARTIAL_COMPLETED_WITH_FAILURES,
        with a traceable per-parent terminal (COMPLETED / REVIEW_REJECTED /
        CAPTURE_FAILED / JUDGMENT_FAILED) recorded on every parent and in
        the completion summary. A parent failure OUTSIDE the per-parent
        self-heal families may never hide inside a success-shaped terminal
        state - it latches a stop instead."""
        self.require(self.state["first_failure"] is None, "Run already stopped; cannot finalize")
        parents = self.state["parents"]
        families = {key: failure_family(parent.get("failed"))
                    for key, parent in parents.items()}
        unexplained = sorted(key for key, family in families.items()
                             if parents[key].get("failed") is not None
                             and family is None)
        self.require(not unexplained,
                     f"Parents failed outside the per-parent self-heal "
                     f"contract: {unexplained}; no success-shaped terminal "
                     f"state may cover them")
        for key, family in families.items():
            parents[key]["terminal"] = ("COMPLETED" if family is None
                                        else PARENT_TERMINAL_BY_FAMILY[family])
        self.state["completion"] = {
            "planned_parents": len(parents),
            "parent_terminals": {key: parents[key]["terminal"]
                                 for key in sorted(parents)},
            "completed_parents": sorted(
                key for key, family in families.items() if family is None),
            "failed_parents": {
                PARENT_TERMINAL_BY_FAMILY[family]: sorted(
                    key for key, f in families.items() if f == family)
                for family in ("review", "capture", "judgment")
                if any(f == family for f in families.values())},
        }
        self.state["status"] = ("PARTIAL_COMPLETED_WITH_FAILURES"
                                if any(f is not None
                                       for f in families.values())
                                else "COMPLETED_NO_RELAUNCH")
        self.save()

    # -- topology ---------------------------------------------------------
    def parent_key(self, work) -> str:
        resolved = Path(work).resolve()
        for parent in self.profile["parents"]:
            base = (self.output_root / parent["task"]
                    / parent["parent"]).resolve()
            if resolved == base or str(resolved).startswith(str(base) + os.sep):
                return f"{parent['task']}/{parent['parent']}"
        raise Stopped(f"Model call outside the parent outputs: {resolved}")

    def parent_config(self, key):
        return next(p for p in self.profile["parents"]
                    if f"{p['task']}/{p['parent']}" == key)

    def work_dir(self, key) -> Path:
        config = self.parent_config(key)
        return self.output_root / config["task"] / config["parent"]

    # -- send gate (component 5) -------------------------------------------
    async def send_gated(self, invoke, *args, **kwargs):
        async with self.send_gate:
            self.gate_in_flight += 1
            self.gate_max_in_flight = max(self.gate_max_in_flight, self.gate_in_flight)
            try:
                return await invoke(*args, **kwargs)
            finally:
                self.gate_in_flight -= 1

    # -- the guard proper (components 1 + 7) --------------------------------
    def reserve_call(self, work, name, harness, timeout, kwargs):
        key = self.parent_key(work)
        state = self.state["parents"][key]
        config = self.parent_config(key)
        policy = self.profile["policy"]
        totals = self.profile["_totals"]
        self.require(self.state["first_failure"] is None,
                     "Run already stopped by an earlier failure; no further calls")
        if state.get("failed") is not None:
            family = failure_family(state["failed"])
            if family is not None:
                # Component 6 per-parent self-heal: a skipped parent
                # (review rejection / capture death / judgment infra
                # outage) is EXPECTED to be dead with zero further
                # authorized calls. The refusal is non-latching (the
                # NotTriggered contract) so a residual attempt can never
                # take the remaining healthy parents down with it - the
                # v103/v108/v109/v111 review-rejection and v104/v105/v106
                # capture-death batch kills.
                raise ParentSkipped(
                    f"{key}: parent skipped - {family} failure "
                    f"({state['failed']}); zero further calls for this parent, "
                    f"the batch continues with the next parent")
            self.require(False, f"{key}: parent already failed; no further calls")
        # COMPONENT 1: the per-call-type model condition. Adaptive decision
        # calls carry the frozen candidate's uniform decision_timeout_s; every
        # other call type carries the policy timeout. The harness binding is
        # absolute in both branches (the v83/v94 blind guard demanded the
        # policy timeout from acquire calls and died on the first one).
        if ACQUIRE_ALIAS.fullmatch(name):
            self.require(harness == policy["harness"]
                         and config["_acquire_timeout"] is not None
                         and timeout == config["_acquire_timeout"],
                         "Model condition changed")
        else:
            self.require(harness == policy["harness"]
                         and timeout == policy["timeout_seconds"],
                         "Model condition changed")
        self.require(len(self.state["call_ledger"])
                     < totals["fresh_review"] + totals["judgment_sends"]
                     + totals["adaptive"] + totals.get("rejudge_sends", 0),
                     "Total model-call hard ceiling reached")
        if name == "judgment-prepare":
            # Grouped-mode local sizing probe (component 10): invoke_json
            # with prepare_only=True returns before any request is written -
            # zero API, so no ledger entry and no budget consumption. Only
            # the frozen driver's grouped path issues it.
            self.require(policy["judgment_grouping"] == "grouped"
                         and state["stage"] == "judgment" and state["capture_done"],
                         f"{key}: judgment-prepare is a grouped-judgment local probe")
            return
        if name == "review-1":
            self.require(not state["review_imported"],
                         f"{key}: review-1 is imported; zero fresh review calls "
                         f"are permitted")
            self.require(state["stage"] == "review" and not state["review_done"],
                         f"{key}: unexpected or duplicate review call")
            self.require(kwargs == {}, "Review cannot carry alternate call options")
        elif JUDGMENT_ALIAS.fullmatch(name):
            self.require(state["stage"] == "judgment" and state["capture_done"],
                         f"{key}: judgment before a completed capture")
            self.require(state["channel_gate"] is True,
                         f"{key}: judgment before the evidence-channel gate passed")
            # COMPONENT 9: a case whose scenario shows no trigger trace is
            # never sent for judgment. Non-latching by design (see
            # NotTriggered): the driver records the slot as UNKNOWN-with-
            # reason and the batch continues.
            scenario_ids = kwargs.get("scenario_ids")
            scenario = scenario_ids[0] if scenario_ids else None
            if scenario in set(state.get("not_triggered") or []):
                raise NotTriggered(
                    f"{key}: {name} not sent: scenario {scenario} shows no trigger "
                    f"trace ({state.get('trigger_problems', {}).get(scenario)}); the "
                    f"case is marked not_triggered (UNKNOWN-with-reason) and stays "
                    f"re-judgeable")
            if policy["judgment_grouping"] == "grouped":
                # COMPONENT 10: in grouped mode fresh sends are GROUP calls
                # (judgment-<group>-rN-a1); a single-name send is authorized
                # only as an a2 re-judge scheduled by plan_rejudge_slots.
                stem = name.removeprefix("judgment-").removesuffix("-a2")
                self.require(JUDGMENT_ALIAS.fullmatch(name).group(3) == "2"
                             and stem in set(state.get("rejudge_slots") or []),
                             f"{key}: {name} is outside the grouped re-judge envelope "
                             f"(fresh single sends are superseded by "
                             f"judgment-<group>-rN-a1 group calls)")
            else:
                # COMPONENT 7: the send whitelist. Imported slots may never
                # re-send; a continuation may authorize exactly one a2 for a
                # previously failed slot.
                self.require(name in set(config["_whitelist"]),
                             f"{key}: {name} is outside the derived judgment send whitelist "
                             f"(imported slots never re-send)")
                alias = JUDGMENT_ALIAS.fullmatch(name)
                stem = f"{alias.group(1)}-r{alias.group(2)}"
                self.require(config["_authorized_calls"].get(stem) == name,
                             f"{key}: {name} is not the authorized attempt for {stem}")
                if self.profile.get("continuation") is not None:
                    binding = config["_slot_bindings"][stem]
                    self.require(kwargs == {
                        "scenario_ids": [binding["scenario_id"]],
                        "atomic_scope": (binding["atom_id"], binding["case_id"]),
                    }, f"{key}: {name} does not match its frozen case scope")
            self.require(name not in state["judgment_slots"],
                         f"{key}: duplicate judgment slot identity")
            self.require(len(state["judgment_slots"])
                         < len(config["_whitelist"]) + config["_rejudge_allowance"],
                         f"{key}: judgment send ceiling reached")
            scope = kwargs.get("atomic_scope")
            self.require(isinstance(scope, tuple) and len(scope) == 2
                         and scenario_ids
                         and scenario_ids[0] in config["scenarios_channels"],
                         f"{key}: judgment scope is not a frozen parent case")
            state["judgment_slots"].append(name)
        elif GROUP_ALIAS.fullmatch(name):
            # COMPONENT 10, grouped envelope: one judgment-<group>-rN-a1 send
            # per compatibility group the frozen driver formed over one
            # scenario's case set. The exact group ids are driver-derived;
            # the launcher enforces the form, the membership (every triple
            # is a frozen (scenario, atom, case) binding of ONE scenario that
            # passed the trigger gate), duplicate identity and the ceiling.
            self.require(policy["judgment_grouping"] == "grouped",
                         f"{key}: grouped judgment dispatch requires "
                         f"policy.judgment_grouping=grouped")
            self.require(state["stage"] == "judgment" and state["capture_done"],
                         f"{key}: judgment before a completed capture")
            self.require(state["channel_gate"] is True,
                         f"{key}: judgment before the evidence-channel gate passed")
            scenario_ids = kwargs.get("scenario_ids")
            group_scenario = scenario_ids[0] if scenario_ids else None
            if group_scenario in set(state.get("not_triggered") or []):
                raise NotTriggered(
                    f"{key}: {name} not sent: the group covers scenario "
                    f"{group_scenario} which shows no trigger trace; gated cases "
                    f"never merge into grouped calls")
            bindings = {tuple(binding) for binding in config["_scenario_bindings"].get(
                group_scenario, [])}
            scope = kwargs.get("check_scope")
            self.require(isinstance(scenario_ids, list) and len(scenario_ids) == 1
                         and group_scenario in config["scenarios_channels"]
                         and kwargs.get("atomic_scope") is None
                         and isinstance(scope, list) and scope
                         and all(isinstance(triple, (tuple, list)) and len(triple) == 3
                                 and all(isinstance(value, str) and value
                                         for value in triple)
                                 and triple[0] == group_scenario
                                 and (triple[1], triple[2]) in bindings
                                 for triple in scope),
                         f"{key}: grouped judgment scope is not one scenario's "
                         f"frozen case set")
            self.require(name not in state["judgment_slots"],
                         f"{key}: duplicate judgment slot identity")
            self.require(len(state["judgment_slots"])
                         < len(config["_whitelist"]) + config["_rejudge_allowance"],
                         f"{key}: judgment send ceiling reached")
            state["judgment_slots"].append(name)
        elif ACQUIRE_ALIAS.fullmatch(name):
            self.require(state["stage"] == "capture" and not state["capture_done"],
                         f"{key}: adaptive decision outside the capture stage")
            total = sum(state["adaptive_calls"].values())
            self.require(total < self.profile["_totals"]["adaptive"],
                         f"{key}: adaptive decision ceiling reached")
            state["adaptive_calls"][name] = True
        else:
            self.require(False, f"{key}: unexpected model call {name}")
        self.state["call_ledger"].append({"parent": key, "name": name})
        self.save()

    def mark_review(self, work, approved, failure="review_rejected"):
        """Component 6, per-parent review skip (the original self-heal
        family): a review rejection (or a review call that itself failed)
        latches ONLY this parent. The frozen driver already continues the
        batch after a review-stage per-parent failure; the historical batch
        kill was this guard's stop() latch, which converted every later
        parent's first reserve_call into a pool-wide pause (4 of 8 p6
        waves: v103/v108/v109/v111 - first parent rejected, 14 innocent
        parents dead beside it in v111; the pool's true material-defect
        rate is 20-40%, so one rejection is evidence about ONE parent,
        never about the batch). A rejected parent leaves ZERO downstream
        calls - nothing to protect. The latching stop survives only for
        the burn/mixing-protection classes: the global call ceiling,
        whitelist violations and identity violations."""
        key = self.parent_key(work)
        state = self.state["parents"][key]
        state["review_done"] = True
        if approved is not True:
            state["failed"] = failure
            state["stage"] = "failed"
            # The call_ledger-shaped audit row (component 6): which parent,
            # which call, which review failure - post-run accounting and the
            # PARTIAL_COMPLETED_WITH_FAILURES terminal state read these.
            if not any(row["parent"] == key
                       for row in self.state["review_rejections"]):
                self.state["review_rejections"].append(
                    {"parent": key, "name": "review-1", "failure": failure})
        else:
            state["stage"] = "capture"
        self.save()

    def _record_parent_failure(self, ledger, key, stage, failed):
        """Append one call_ledger-shaped audit row to a per-parent failure
        ledger (component 6 self-heal), once per parent."""
        if not any(row["parent"] == key for row in self.state[ledger]):
            self.state[ledger].append(
                {"parent": key, "stage": stage, "failure": failed})

    def mark_capture(self, work, error=None):
        """Component 6 self-heal, capture family: a capture death (the
        guarded execute_plan raised - plan/environment mismatch, adaptive
        transmission death, capture InvalidAttempt; the v104/v105/v106
        batch kills) and an evidence-channel refusal latch ONLY this
        parent. The frozen driver already continues the batch after a
        capture-stage per-parent failure (CandidateFailure("capture", ...)
        is terminal for the prebuilt candidate but pool-local); the
        historical batch kill was this guard's stop() latch. A
        capture-dead parent never reaches judgment, so its whole judgment
        envelope is deducted downstream. Capture-before-review stays a
        latching contract violation (require)."""
        key = self.parent_key(work)
        state = self.state["parents"][key]
        config = self.parent_config(key)
        if error is not None:
            state["failed"] = f"capture_failure:{error}"
            state["stage"] = "failed"
            self._record_parent_failure("capture_failures", key,
                                        "capture", state["failed"])
            self.save()
            return
        self.require(state["review_done"], f"{key}: capture before review")
        state["capture_done"] = True
        report, problem = channel_report(Path(work), config)
        state["channel_report"] = report
        if problem is None:
            state["channel_gate"] = True
            state["stage"] = "judgment"
            # Component 9 runs beside the passed channel gate: scenarios
            # without trigger traces are marked (never a batch stop).
            self.apply_trigger_gate(key)
        else:
            state["failed"] = f"channel_gate:{problem}"
            state["stage"] = "failed"
            self._record_parent_failure("capture_failures", key,
                                        "channel_gate", state["failed"])
        self.save()

    def mark_judgment_failure(self, key, kind):
        """Record a local outage without stopping the other parents."""
        state = self.state["parents"][key]
        if state.get("failed") is not None:
            return  # an earlier per-parent failure already owns this parent
        state["failed"] = f"judgment_failure:{kind}"
        state["stage"] = "failed"
        self._record_parent_failure("judgment_failures", key,
                                    "judgment", state["failed"])
        self.save()

    def mark_imported_capture(self, key):
        """Re-run the channel gate over imported capture bytes (v90
        mark_imported_capture: the imported evidence must still pass)."""
        state = self.state["parents"][key]
        config = self.parent_config(key)
        report, problem = channel_report(self.work_dir(key), config)
        state["channel_report"] = report
        self.require(problem is None,
                     f"{key}: imported evidence no longer passes the channel gate: "
                     f"{problem}")
        state["channel_gate"] = True
        self.apply_trigger_gate(key)
        self.save()

    def apply_trigger_gate(self, key):
        """Component 9 live pass: compute the trigger report over the captured
        (or imported) runtime evidence, record it in launch-state beside
        channel_report, and pre-write the not_triggered slot files through the
        driver's OWN preflight_error skip contract (slots/*.json with
        verdict UNKNOWN, judgment_completed False, preflight_error
        "not_triggered: <reason>") so those cases are never dispatched for
        judgment - the driver skips preflight-marked slots in both single and
        grouped mode. Conservative by design: never stops the batch, spends
        zero API calls, and leaves every gated case re-judgeable (a
        continuation owns the slot under the documented mutable-slot import
        contract). Imported slots are never overwritten (byte-pinned
        evidence)."""
        state = self.state["parents"][key]
        config = self.parent_config(key)
        report, problems = trigger_report(self.work_dir(key), config)
        state["trigger_report"] = report
        state["trigger_problems"] = problems or {}
        gated = sorted(problems or {})
        state["not_triggered"] = gated
        imported = set(config.get("imported_slots") or [])
        slots = sorted(stem for stem, binding in config["_slot_bindings"].items()
                       if binding["scenario_id"] in set(gated) and stem not in imported)
        state["not_triggered_slots"] = slots
        if slots:
            slots_dir = self.work_dir(key) / "slots"
            slots_dir.mkdir(parents=True, exist_ok=True)
            for stem in slots:
                binding = config["_slot_bindings"][stem]
                write(slots_dir / f"{stem}.json", {
                    **binding,
                    "verdict": "UNKNOWN", "judgment_completed": False,
                    "accepted_attempt": None, "first_attempt": {"valid": False},
                    "attempt_limit": 1,
                    "preflight_error": NOT_TRIGGERED_PREFIX
                                       + state["trigger_problems"][binding["scenario_id"]],
                    "not_triggered": True,
                })
        self.save()
        return gated

    def verify_judgments(self, work, full):
        """COMPONENT 2: the three-layer set equivalence - planned slot names
        == slot files on disk == guard ledger slots (T012 v87 fix) - extended
        for the trigger gate (gated slots are the recorded UNKNOWN-with-reason
        files, never dispatched) and the grouped envelope (fresh sends are
        group calls; the retained judgment-groups.json is verified against
        the frozen plan and dual-judgment independence - two votes, two calls -
        is asserted per case). A parent whose judgment stage died of a local
        infra outage (component 6 self-heal) additionally accepts exactly the
        driver's recorded casualty shapes: dispatched-once transmission
        casualties (UNKNOWN verdict + infra error kind) and the unsent queue
        (no slot file at all, corroborated by resume-status.json)."""
        key = self.parent_key(work)
        state = self.state["parents"][key]
        config = self.parent_config(key)
        grouped = self.profile["policy"]["judgment_grouping"] == "grouped"
        self.require(state["channel_gate"] is True,
                     f"{key}: judgments without a passed gate")
        expected = set(config["_slots"])
        # Component 6 self-heal, judgment family: the driver recorded its
        # per-slot casualties and the unsent queue in resume-status.json
        # BEFORE raising JudgeInfrastructureInterrupted; a healthy parent
        # may never show either shape (unsent stays empty outside the
        # casualty mode, so the strict three-layer equivalence is the
        # default behavior, byte for byte).
        casualty_mode = failure_family(state.get("failed")) == "judgment"
        unsent = set()
        if casualty_mode:
            resume_path = Path(work) / "resume-status.json"
            self.require(resume_path.is_file(),
                         f"{key}: judgment-failed parent retained no "
                         f"resume-status.json")
            resume = read(resume_path)
            unsent = {name[:-5] for name in resume.get("unsent_slots") or []
                      if isinstance(name, str) and name.endswith(".json")}
            self.require(unsent <= expected
                         and isinstance(resume.get("interruption"), dict)
                         and resume["interruption"].get("kind")
                         == state["failed"].split(":", 1)[1],
                         f"{key}: resume-status.json does not corroborate the "
                         f"recorded judgment infra outage")
            state["judgment_unsent_slots"] = sorted(unsent)
        slot_files = sorted((Path(work) / "slots").glob("*.json"))
        stems = {path.stem for path in slot_files}
        retained_unsent = set()
        if casualty_mode and self.profile.get("continuation") is not None:
            sent = set(state["judgment_slots"])
            retained_unsent = {stem for stem in config["continuation_retry_slots"]
                               if config["_authorized_calls"][stem] not in sent}
            state["judgment_unsent_slots"] = sorted(unsent | retained_unsent)
        self.require(len(slot_files) == len(stems) == len(expected - unsent),
                     f"{key}: expected {len(expected - unsent)} slot files, "
                     f"found {len(slot_files)} "
                     f"(planned = scenarios x atomic_checks x 2; the T012 duo v86 "
                     f"atom-case miscount class)")
        self.require(stems == expected - unsent,
                     f"{key}: slot file set != planned judgment slots")
        imported = set(config.get("imported_slots") or [])
        gated = set(state.get("not_triggered_slots") or [])
        single_calls = {name for name in state["judgment_slots"]
                        if JUDGMENT_ALIAS.fullmatch(name)}
        single_ledger = {f"{alias.group(1)}-r{alias.group(2)}"
                         for name in single_calls
                         for alias in [JUDGMENT_ALIAS.fullmatch(name)] if alias}
        if grouped:
            # The retained grouping manifest is the driver's own group
            # derivation; the launcher proves it against the frozen plan.
            groups_path = Path(work) / "judgment-groups.json"
            self.require(groups_path.is_file(),
                         f"{key}: grouped run retained no judgment-groups.json")
            groups_doc = read(groups_path)
            groups = groups_doc.get("groups") if isinstance(groups_doc, dict) else None
            self.require(isinstance(groups_doc, dict)
                         and groups_doc.get("schema") == "atomic-judge-groups/v1"
                         and isinstance(groups, list) and groups
                         and isinstance(groups_doc.get("max_cases"), int)
                         and groups_doc["max_cases"] >= 1,
                         f"{key}: retained judgment-groups.json is not a valid "
                         f"atomic-judge-groups/v1 manifest")
            cover, valid_ids, group_stems = set(), set(), {}
            for group in groups:
                members = group.get("slots") if isinstance(group, dict) else None
                group_id = group.get("id") if isinstance(group, dict) else None
                # The retained manifest stores slot FILE names (0001-r1.json).
                stems_here = ({name[:-5] if name.endswith(".json") else name
                               for name in members}
                              if isinstance(members, list) else None)
                self.require(isinstance(group_id, str)
                             and re.fullmatch(r"g\d{4}-r[12]", group_id or "")
                             and isinstance(stems_here, set) and stems_here
                             and stems_here <= expected
                             and len(stems_here) == len(members) <= groups_doc["max_cases"]
                             and group_id not in group_stems and not cover & stems_here,
                             f"{key}: group {group_id!r} is malformed")
                scenarios = {config["_slot_bindings"][stem]["scenario_id"]
                             for stem in stems_here}
                repeats = {config["_slot_bindings"][stem]["repeat"]
                           for stem in stems_here}
                self.require(len(scenarios) == 1 and repeats == {int(group_id[-1])},
                             f"{key}: group {group_id} spans several scenarios/repeats "
                             f"(a group is one scenario's case set for one repeat)")
                group_stems[group_id] = sorted(stems_here)
                cover |= stems_here
                valid_ids.add(f"judgment-{group_id}-a1")
            self.require(cover == expected,
                         f"{key}: judgment-groups coverage != planned slots")
            dispatched_groups = {name for name in state["judgment_slots"]
                                 if GROUP_ALIAS.fullmatch(name)}
            self.require(dispatched_groups <= valid_ids,
                         f"{key}: a dispatched group is outside the retained grouping")
            state["judgment_groups"] = groups_doc
            # Driver-side drops (grouped capacity/local preflight) are send-
            # exempt but must be recorded as such on the slot files.
            dropped = {path.stem for path in slot_files
                       if read(path).get("preflight_error")} - gated
            stems_by_call = {f"judgment-{group_id}-a1": stems
                             for group_id, stems in group_stems.items()}
            dispatched_members = cover & {
                stem for name in dispatched_groups
                for stem in stems_by_call.get(name, ())}
            self.require((expected - imported - gated - dropped - unsent)
                         == dispatched_members | single_ledger,
                         f"{key}: ledger judgment coverage != sendable slot files "
                         f"(planned minus imported, not_triggered, driver drops "
                         f"and the recorded unsent queue)")
        else:
            expected_calls = {config["_authorized_calls"][stem]
                              for stem in stems - imported - gated - retained_unsent}
            self.require(single_calls == expected_calls,
                         f"{key}: ledger judgment slots != authorized slot calls")
        invocations = set()
        per_case = {}
        casualties = set()
        grouped_missing = set()
        retained_groups = {}
        returned_kind = None

        def retained_group(call):
            if call not in retained_groups:
                response, validation = full.retained_judgment(work, call, allow_partial=True)
                self.require(response is not None and isinstance(validation, dict),
                             f"{key}: {call} lacks retained host validation")
                if validation.get("valid") is not True:
                    members = set(stems_by_call[call]) - imported - gated - dropped - unsent
                    scope = {tuple(config["_slot_bindings"][stem][field]
                                   for field in ("scenario_id", "atom_id", "case_id"))
                             for stem in members}
                    reservation = read(Path(work) / "judgment-batches" /
                                       f"{call.removeprefix('judgment-')}.json")
                    reservation_slots = reservation.get("members") or []
                    self.require(reservation.get("schema") == "atomic-judge-batch/v1"
                                 and reservation.get("name") == call
                                 and reservation.get("group_id") == call.removeprefix("judgment-").removesuffix("-a1")
                                 and len(reservation_slots) == len(members)
                                 and {row["slot"] for row in reservation_slots} == {f"{stem}.json" for stem in members}
                                 and all(row.get("attempt") == 1 and row.get("attempt_limit") == 1
                                         and all(row.get(field) == value for field, value
                                                 in config["_slot_bindings"][row["slot"][:-5]].items())
                                         for row in reservation_slots),
                                 f"{key}: {call} partial group reservation disagrees")
                    try:
                        accepted, missing = verified_partial_group(response, validation, scope)
                    except ValueError as error:
                        self.require(False, f"{key}: {call}: {error}")
                else:
                    accepted, missing = None, set()
                retained_groups[call] = response, accepted, missing
            return retained_groups[call]

        for path in slot_files:
            slot = read(path)
            stem = path.stem
            if stem in imported:
                continue  # byte-imported votes carry their own historical identity
            if stem in retained_unsent:
                document = next(d for d in self.profile["identity"]["imports"]
                                if (d["task"], d["parent"]) == (config["task"], config["parent"]))
                self.require(sha(path) == import_body(self.profile, document)["include"][f"slots/{path.name}"],
                             f"{key}: unsent continuation slot {stem} changed")
                continue
            if stem in gated:
                # Component 9 audit: the gated slot must be exactly the
                # recorded UNKNOWN-with-reason marker (never dispatched).
                self.require(slot.get("verdict") == "UNKNOWN"
                             and slot.get("judgment_completed") is False
                             and str(slot.get("preflight_error", "")).startswith(
                                 NOT_TRIGGERED_PREFIX),
                             f"{key}: slot {stem} is not the recorded not_triggered "
                             f"UNKNOWN-with-reason")
                continue
            if grouped and slot.get("preflight_error"):
                # Driver-side grouped drop (capacity/local preflight): an
                # unsent, recorded, re-judgeable case - not a verdict.
                self.require(slot.get("verdict") == "UNKNOWN"
                             and slot.get("judgment_completed") is False,
                             f"{key}: slot {stem} carries a preflight drop without "
                             f"its UNKNOWN record")
                continue
            if (casualty_mode and slot.get("judgment_completed") is not True
                    and slot.get("verdict") == "UNKNOWN"
                    and slot.get("last_error_kind") in JUDGMENT_CASUALTY_KINDS):
                # Component 6 casualty: dispatched once, killed by the
                # recorded infra outage - an UNKNOWN placeholder with the
                # error marker, never a verdict, stays re-judgeable.
                casualties.add(stem)
                continue
            if not grouped and not casualty_mode and slot.get("judgment_completed") is not True:
                # A normal return can contain an exhausted transport attempt.
                # UNKNOWN without a final, bound failure is not a casualty.
                kind = slot.get("last_error_kind")
                call = config["_authorized_calls"][stem]
                self.require(slot.get("judgment_completed") is False
                             and slot.get("verdict") == "UNKNOWN"
                             and "accepted_attempt" in slot and slot["accepted_attempt"] is None
                             and not slot.get("preflight_error")
                             and all(slot.get(field) == value for field, value
                                     in config["_slot_bindings"][stem].items())
                             and kind in JUDGMENT_CASUALTY_KINDS
                             and slot.get("attempt_limit") == int(call.rsplit("-a", 1)[1]),
                             f"{key}: slot {stem} not completed or a transient casualty")
                try:
                    verifier = getattr(full, "retained_provider_failure", None)
                    receipt = verifier(work, call) if verifier else None
                except (OSError, ValueError, KeyError, TypeError) as error:
                    self.require(False, f"{key}: {call} failure receipt did not replay: {error}")
                self.require(receipt is not None, f"{key}: {call} has no verified failure receipt")
                process, invocation = receipt
                policy = self.profile["policy"]
                model = policy["harness"].split("+", 1)[-1]
                status = process.get("http_status")
                if status is None:
                    transient = (kind == "service" and process.get("capacity_check") is None
                                 and process.get("error", "").startswith(
                                     ("_TransportFailure:", "URLError:", "TimeoutError:")))
                else:
                    transient = bool(process.get("response_sha256")) and (
                        (kind == "rate_limit" and status == 429)
                        or (kind == "service" and type(status) is int and 500 <= status < 600))
                self.require(process.get("status") == "failed" and process.get("finished_at")
                             and transient and full.provider_failure_kind(process) == kind
                             and process.get("model") == model
                             and process.get("actual_model") in (None, model)
                             and process.get("endpoint_sha256")
                             == hashlib.sha256(policy["base_url"].encode()).hexdigest()
                             and process.get("max_output_tokens") == policy["max_output_tokens"]
                             and not (invocation / "host-validation.json").exists(),
                             f"{key}: {call} is not a verified transient failure")
                casualties.add(stem)
                returned_kind = returned_kind or kind
                continue
            if (grouped and slot.get("judgment_completed") is False
                    and slot.get("last_error_kind") == "invalid_scene_attempt"):
                calls = [name for name in dispatched_groups if stem in stems_by_call[name]]
                self.require(len(calls) == 1 and slot.get("verdict") == "UNKNOWN",
                             f"{key}: slot {stem} lacks a dispatched group for its host rejection")
                call = calls[0]
                _, _, missing = retained_group(call)
                binding = config["_slot_bindings"][stem]
                self.require(slot.get("batch_attempt")
                             == f"judgment-batches/{call.removeprefix('judgment-')}.json"
                             and all(slot.get(field) == value for field, value in binding.items())
                             and tuple(binding[field] for field in ("scenario_id", "atom_id", "case_id")) in missing,
                             f"{key}: slot {stem} is not a verified missing group member")
                grouped_missing.add(stem)
                continue
            if slot.get("batch_attempt"):
                # Grouped member: its accepted vote is the GROUP call.
                alias = re.fullmatch(r"judgment-(g\d{4})-r([12])-a(\d+)-parsed\.json",
                    slot.get("judgment") or "")
                call = (f"judgment-{alias.group(1)}-r{alias.group(2)}-a{alias.group(3)}"
                        if alias else None)
                self.require(grouped and alias is not None
                             and alias.group(2) == stem[-1]
                             and alias.group(3) == "1"
                             and slot.get("judgment_completed") is True
                             and slot.get("verdict") in {"PASS", "FAIL", "UNKNOWN"}
                             and slot.get("process") == f"{call}-process.json"
                             and call in dispatched_groups and stem in stems_by_call[call]
                             and slot.get("batch_attempt")
                             == f"judgment-batches/{alias.group(1)}-r{alias.group(2)}-a1.json",
                             f"{key}: slot {stem} not completed as a one-shot a1 "
                             f"grouped judgment")
            else:
                alias = re.fullmatch(
                    r"judgment-(\d{4})-r([12])-a(\d+)-parsed\.json", slot.get("judgment", ""))
                call = f"judgment-{stem}-a{alias.group(3)}" if alias else None
                self.require(alias is not None
                             and f"{alias.group(1)}-r{alias.group(2)}" == stem
                             and alias.group(3) in {"1", "2"}
                             and slot.get("judgment_completed") is True
                             and slot.get("verdict") in {"PASS", "FAIL", "UNKNOWN"}
                             and slot.get("process") == f"judgment-{stem}-a{alias.group(3)}-process.json"
                             and config["_authorized_calls"].get(stem)
                             == f"judgment-{stem}-a{alias.group(3)}",
                             f"{key}: slot {stem} not completed as an authorized judgment")
            if slot.get("batch_attempt"):
                response, accepted, _ = retained_group(call)
                if accepted is not None:
                    binding = config["_slot_bindings"][stem]
                    member = tuple(binding[field] for field in ("scenario_id", "atom_id", "case_id"))
                    self.require(all(slot.get(field) == value for field, value in binding.items())
                                 and accepted.get(member) == slot["verdict"],
                                 f"{key}: slot {stem} lacks valid host acceptance")
            else:
                response, validation = full.retained_judgment(work, call)
                self.require(response is not None and validation is not None
                             and validation.get("valid") is True,
                             f"{key}: slot {stem} lacks valid host acceptance")
            invocation_path = str(Path(response.invocation_path).resolve()
                                  if Path(response.invocation_path).is_absolute()
                                  else (Path(work) / response.invocation_path).resolve())
            if grouped:
                # Dual-judgment independence in grouped mode is per case: the
                # two repeat slots of one case must never share a call (the
                # group members of ONE repeat legitimately share theirs).
                entry = per_case.setdefault((slot.get("atom_id"), slot.get("case_id")),
                                            {"calls": set(), "repeats": 0})
                entry["calls"].add(call)
                entry["repeats"] += 1
            else:
                self.require(invocation_path not in invocations,
                             "repeated invocation identity")
            invocations.add(invocation_path)
        if grouped:
            for (atom_id, case_id), entry in per_case.items():
                self.require(len(entry["calls"]) == entry["repeats"],
                             f"{key}: case {atom_id}/{case_id} repeats share one "
                             f"judgment call (two votes must be two calls)")
        if returned_kind:
            resume_path = Path(work) / "resume-status.json"
            self.require(resume_path.is_file(), f"{key}: missing judgment resume status")
            resume = read(resume_path)
            self.require(resume.get("status") == "NEEDS_ATTENTION"
                         and resume.get("interruption", False) is None
                         and resume.get("unsent_slots") == []
                         and resume.get("planned_slots") == len(expected)
                         and resume.get("completed_slots") == len(expected - casualties - gated),
                         f"{key}: resume status does not corroborate the returned casualties")
            state["judgment_returned_partial"] = True
            state["judgment_unsent_slots"] = []
        if casualty_mode or returned_kind:
            state["judgment_casualty_slots"] = sorted(casualties)
        if grouped_missing:
            state["grouped_missing_slots"] = sorted(grouped_missing)
        state["judgments_verified"] = len(slot_files)
        if returned_kind:
            self.mark_judgment_failure(key, returned_kind)
        else:
            self.save()

    def schedule_rejudge(self, key, work):
        """COMPONENT 10, grouped mode only: after the grouped responses are
        parsed and verified, schedule ONE single re-judge send
        (judgment-<slot>-a2, counted in the budget) for every case slot whose
        verdict is UNKNOWN or whose accepted group contains a FAIL. The
        schedule is recorded in launch-state and archived as
        rejudge-plan.json - the continuation contract. The frozen driver
        reuses retained grouped receipts, so the re-judge sends dispatch from
        the continuation profile that owns those slots (the v90
        imported-slot whitelist pattern); within THIS run the guard accepts
        exactly the scheduled a2 names should a driver path present them."""
        state = self.state["parents"][key]
        config = self.parent_config(key)
        records = []
        for path in sorted((Path(work) / "slots").glob("*.json")):
            slot = read(path)
            slot["_stem"] = path.stem
            records.append(slot)
        imported = set(config.get("imported_slots") or [])
        gated = set(state.get("not_triggered_slots") or [])
        plan = {stem: row for stem, row in plan_rejudge_slots(records).items()
                if stem not in imported and stem not in gated}
        state["rejudge_slots"] = plan
        if plan:
            write(Path(work) / "rejudge-plan.json", {
                "schema": "hardbench37-launcher-rejudge-plan/v1",
                "parent": key,
                "slots": plan,
                "budget": {"rejudge_calls": len(plan),
                           "allowance": config["_rejudge_allowance"]},
                "note": "single re-judge sends (judgment-<slot>-a2); dispatch from "
                        "the continuation profile that owns these slots",
            })
        self.save()
        return plan

    def tolerated_incomplete(self, key, work):
        """Slot stems whose incompleteness is a recorded, authorized outcome
        rather than a broken one-shot run: the trigger gate's not_triggered
        markers, plus (grouped mode only) the driver's own preflight drops
        (grouped-call capacity / local payload). Everything else must be
        completed."""
        state = self.state["parents"][key]
        tolerated = set(state.get("not_triggered_slots") or []) | set(state.get("grouped_missing_slots") or [])
        if self.profile["policy"]["judgment_grouping"] == "grouped":
            for path in sorted((Path(work) / "slots").glob("*.json")):
                slot = read(path)
                if (path.stem not in tolerated and slot.get("preflight_error")
                        and slot.get("judgment_completed") is not True):
                    tolerated.add(path.stem)
        return tolerated

    def verify_run_completion(self, key, work):
        """The post-run per-parent status check (factored from launch() so the
        conservative trigger-gate semantics are testable): a parent skipped
        by ANY per-parent self-heal family (review rejection, capture death,
        judgment infra outage) is accepted as exactly that. A locally
        exhausted judgment stage that returned keeps its slot accounting.
        A raised failure keeps the driver's
        own per-parent failure record with zero slot accounting in the
        parent result (ERROR/NEEDS_RETRY, no planned/completed slots; the
        real v111 shape; judgment casualties are accounted separately by
        verify_judgments); every other parent must satisfy completed_slots
        == planned minus exactly the tolerated incomplete stems, with the
        driver status COMPLETED when nothing is tolerated. Batch-level,
        this accepts completed == planned - per-parent failure deductions -
        gated (an unexplained failure never reaches this check - it
        latches a stop)."""
        parent = self.parent_config(key)
        state = self.state["parents"][key]
        status = read(Path(work) / "validation-status.json")
        if state.get("judgment_returned_partial"):
            self.require(status.get("status") == "NEEDS_RETRY"
                         and status.get("planned_slots") == len(parent["_slots"])
                         and status.get("completed_slots") == state["judgments_verified"]
                         - len(state["judgment_casualty_slots"]) - len(state["not_triggered_slots"]),
                         f"{key}: driver slot accounting does not corroborate the returned casualties")
            return
        if failure_family(state.get("failed")) is not None:
            # Component 6 self-heal: the guard's skip must be corroborated
            # by the driver's own per-parent failure record, and no
            # COMPLETED slot accounting may hide under the skip (judgment
            # casualties live in the slot-file layer, verified separately).
            self.require(status.get("status") in {"ERROR", "NEEDS_RETRY"}
                         and status.get("planned_slots") in (None, 0)
                         and status.get("completed_slots") in (None, 0),
                         f"{key}: skipped parent must carry the driver's own "
                         f"failure record with zero judgment accounting "
                         f"(found status={status.get('status')!r}, "
                         f"planned={status.get('planned_slots')!r}, "
                         f"completed={status.get('completed_slots')!r})")
            return
        tolerated = self.tolerated_incomplete(key, work)
        self.require(status.get("planned_slots") == len(parent["_slots"])
                     and status.get("completed_slots")
                     == len(parent["_slots"]) - len(tolerated)
                     and status.get("status")
                     == ("COMPLETED" if not tolerated else "NEEDS_RETRY"),
                     f"{key}: incomplete one-shot run")

    def verify_run_ledger(self, key):
        """The post-run judgment dispatch check (factored from launch()):
        single mode - the dispatched judgments equal the send whitelist
        minus the never-sent gated slots, minus a review/capture-skipped
        parent's ENTIRE envelope (its slots never send - the v90
        imported-slot deduction pattern applied at run time) and minus a
        judgment-failed parent's recorded unsent queue (its dispatched
        slots and casualties are all accounted), exactly; grouped mode -
        every dispatched name is an authorized group call or scheduled
        re-judge send, without duplicates, within the derived envelope (a
        review/capture-skipped parent dispatches none and passes
        trivially)."""
        parent = self.parent_config(key)
        names = [row["name"] for row in self.state["call_ledger"]
                 if row["parent"] == key]
        judgments = sorted(name for name in names if name.startswith("judgment-"))
        self.require(names.count("review-1")
                     == parent.get("fresh_review_calls", 0),
                     f"{key}: exactly the authorized review count may dispatch")
        if self.profile["policy"]["judgment_grouping"] == "grouped":
            self.require(len(judgments) == len(set(judgments)),
                         f"{key}: duplicate judgment dispatch identity")
            self.require(all(GROUP_ALIAS.fullmatch(name)
                             or (JUDGMENT_ALIAS.fullmatch(name)
                                 and name.removeprefix("judgment-").removesuffix("-a2")
                                 in set(self.state["parents"][key]["rejudge_slots"]))
                             for name in judgments),
                         f"{key}: a dispatched judgment is outside the grouped "
                         f"envelope (group a1 calls and scheduled re-judge a2 "
                         f"sends only)")
            self.require(len(judgments)
                         <= len(parent["_whitelist"]) + parent["_rejudge_allowance"],
                         f"{key}: grouped judgment send envelope exceeded")
        else:
            family = failure_family(self.state["parents"][key].get("failed"))
            if family in ("review", "capture"):
                # Component 6 whitelist deduction: a review/capture-skipped
                # parent's judgment slots are all subtracted - its expected
                # dispatch set is empty.
                self.require(judgments == [],
                             f"{key}: a {family}-skipped parent dispatches zero "
                             f"judgment sends (its whole envelope is deducted)")
                return
            gated = set(self.state["parents"][key]["not_triggered_slots"] or [])
            unsent = (set(self.state["parents"][key].get(
                "judgment_unsent_slots") or [])
                if family == "judgment" else set())
            effective = sorted(name for stem, name in parent["_authorized_calls"].items()
                               if stem not in gated | unsent)
            self.require(judgments == effective,
                         f"{key}: the dispatched judgments must equal the send "
                         f"whitelist exactly (one-shot; imported slots never "
                         f"re-send; not_triggered and unsent slots never send)")


@contextmanager
def guarded_runner(profile, modules, guard):
    driver, full, scene = modules
    original_import, original_execute = driver.import_prebuilt_candidate, driver.execute_plan
    original_invoke, original_judge = driver.invoke_json, driver.judge_checkpoint
    registry_path = root_path(profile["identity"]["registry"])

    def import_one(work, descriptor):
        key = guard.parent_key(work)
        task, name = key.split("/", 1)
        exact = next(row for row in read(registry_path)["candidates"]
                     if row["task_id"] == task and row["parent_id"] == name)
        guard.require(descriptor == exact,
                      f"{key}: only the exact registry candidate may be imported")
        return original_import(work, descriptor)

    async def invoke(work, prompt, name, harness, timeout, **kwargs):
        guard.reserve_call(work, name, harness, timeout, kwargs)
        try:
            result = await guard.send_gated(original_invoke, work, prompt, name,
                                            harness, timeout, **kwargs)
        except BaseException as error:
            if name == "review-1":
                guard.mark_review(work, None,
                                  failure=f"review_exception:{type(error).__name__}")
            raise
        if name == "review-1":
            guard.mark_review(work, isinstance(result, dict) and result.get("approved"))
        return result

    async def execute(game, entry, plan, work, **kwargs):
        key = guard.parent_key(work)
        guard.require(not guard.parent_config(key)["_capture_imported"],
                      f"{key}: capture replay attempted; the retained receipt "
                      f"must be reused")
        guard.state["parents"][key]["stage"] = "capture"
        guard.save()
        try:
            runtime = await original_execute(game, entry, plan, work, **kwargs)
        except BaseException as error:
            guard.mark_capture(work, type(error).__name__)
            raise
        guard.mark_capture(work, None)
        if guard.state["parents"][key].get("failed") is not None:
            # The channel gate refused judgment for THIS parent (component 6
            # self-heal): abort the parent's acquisition instead of letting
            # the driver walk into judge_checkpoint, whose channel-gate
            # require would latch the whole batch. The driver wraps this
            # ValueError-born refusal as CandidateFailure("capture", ...) -
            # terminal per-parent ERROR, batch continues.
            raise ParentSkipped(
                f"{key}: capture refused judgment "
                f"({guard.state['parents'][key]['failed']}); the parent is "
                f"skipped and the batch continues")
        return runtime

    @wraps(original_judge)
    async def judge(work, frozen, limiter, **kwargs):
        key = guard.parent_key(work)
        continuation = guard.profile.get("continuation")
        expected_kwargs = ({"retry_failed": continuation["retry_session"],
                            "extra_attempts": continuation["extra_attempts"]}
                           if continuation else {})
        guard.require(kwargs == expected_kwargs
                      and frozen["manifest"]["policy"]["max_attempts"] == 1
                      and frozen["manifest"]["policy"].get("judgment_grouping", "single")
                      == DRIVER_GROUPING[guard.profile["policy"]["judgment_grouping"]],
                      "Judge retry, partial, or grouping override is forbidden")
        guard.require(guard.state["parents"][key]["channel_gate"] is True,
                      f"{key}: judge_checkpoint reached without a passed channel gate")
        try:
            slots = await original_judge(work, frozen, limiter, **kwargs)
        except BaseException as error:
            # Component 6 self-heal, judgment family: judge_checkpoint
            # raises JudgeInfrastructureInterrupted AFTER recording its
            # per-slot casualties and the unsent queue (resume-status.json).
            # The driver's local-outage kinds never pause the pool, so the
            # launcher owns the failure per-parent; credential/class kinds
            # stop the shared credentials pool-wide and stay latching, as
            # does every non-infra exception (identity/integrity class).
            if (isinstance(error, full.JudgeInfrastructureInterrupted)
                    and getattr(error, "kind", None) in JUDGMENT_CASUALTY_KINDS):
                guard.mark_judgment_failure(key, error.kind)
            else:
                guard.stop(f"{key}: judge: {type(error).__name__}")
            raise
        guard.require(guard.state["first_failure"] is None, "Run already stopped during judgment")
        guard.verify_judgments(work, full)
        if guard.profile["policy"]["judgment_grouping"] == "grouped":
            guard.schedule_rejudge(key, work)
        return slots

    def no_prompt(*args, **kwargs):
        raise Stopped("MAIN must inject the credential via the environment; "
                      "interactive credential reading is disabled")

    with ExitStack() as stack:
        for module in (driver, full, scene):
            stack.enter_context(patch.object(module, "invoke_json", invoke))
        stack.enter_context(patch.object(driver, "import_prebuilt_candidate", import_one))
        stack.enter_context(patch.object(driver, "execute_plan", execute))
        stack.enter_context(patch.object(driver, "judge_checkpoint", judge))
        stack.enter_context(patch.object(driver.getpass, "getpass", no_prompt))
        if hasattr(driver, "needs_automatic_retry"):
            original_needs_retry = driver.needs_automatic_retry

            def needs_automatic_retry(work, slots):
                # A new send requires the launcher's explicit continuation,
                # not the current driver's built-in second pass.
                if guard.state["parents"][guard.parent_key(work)].get("judgment_returned_partial"):
                    return False
                return original_needs_retry(work, slots)

            stack.enter_context(patch.object(driver, "needs_automatic_retry", needs_automatic_retry))
        yield


# -------------------------------------------------------------- env + launch

def pin_parameter_env(profile, env=None):
    """COMPONENT 4: pin the parameter env to the frozen policy (T092 v97).
    The stage/scene identities recompute under these env vars; an env drift
    would invalidate every imported receipt, so contradictions stop loudly."""
    target = os.environ if env is None else env
    policy = profile["policy"]
    values = {
        "JUDGE_API_PROTOCOL": policy["api_protocol"],
        "JUDGE_REASONING_EFFORT": policy["reasoning_effort"],
        "JUDGE_MAX_OUTPUT_TOKENS": str(policy["max_output_tokens"]),
    }
    for var, value in values.items():
        current = target.get(var)
        if current is not None and current != value:
            raise Stopped(f"{var}={current!r} contradicts the frozen policy "
                          f"({value!r}); the imported receipts bind this parameter identity")
        target.setdefault(var, value)
    return values


async def launch(profile, modules, acceptance_path):
    validate_acceptance(profile, acceptance_path)
    output = ROOT / profile["output_name"]
    if os.path.lexists(output):
        raise Stopped("Formal output already exists; no resume or alternate "
                      "output is allowed")
    if not os.environ.get("JUDGE_API_KEY"):
        raise Stopped("MAIN must inject the model credential via JUDGE_API_KEY")
    pin_parameter_env(profile)
    verify_pins(profile["_pins"])
    guard = Guard(profile)
    pins = profile["_pins"]
    manifest_path = root_path(profile["identity"]["manifest"])
    reservation = {
        "schema": DISPATCH_SCHEMA, "extension_id": profile["extension_id"],
        "identity_policy": profile["identity"]["policy_mode"],
        "manifest": str(manifest_path), "manifest_sha256": pins[manifest_path],
        "registry": str(root_path(profile["identity"]["registry"])),
        "registry_sha256": pins[root_path(profile["identity"]["registry"])],
        "output": str(output),
        "parents": {f"{p['task']}/{p['parent']}": {
            "slots": len(p["_slots"]),
            "judgment_send_whitelist": p["_whitelist"],
            "imported_slots": p.get("imported_slots") or [],
            **({"judgment_grouping": "grouped",
                "group_send_envelope": len(p["_whitelist"]),
                "group_send_form": "judgment-<group>-rN-a1 (one-shot a1)",
                "rejudge_allowance": p["_rejudge_allowance"]}
               if profile["policy"]["judgment_grouping"] == "grouped" else {})}
            for p in profile["parents"]},
        "limits": expected_acceptance(profile)["limits"],
        "implicit_resume_or_retry": False,
    }
    write(ROOT / (profile["output_name"] + ".dispatch.json"), reservation,
          exclusive=True)
    try:
        output.mkdir()
        for document in profile["identity"].get("imports") or []:
            key = f"{document['task']}/{document['parent']}"
            task, name = key.split("/", 1)
            materialize_import(profile, document, output / task / name)
        for parent in profile["parents"]:
            if parent["_capture_imported"]:
                guard.mark_imported_capture(f"{parent['task']}/{parent['parent']}")
        with guarded_runner(profile, modules, guard):
            run_kwargs = {}
            if profile.get("continuation") is not None:
                run_kwargs.update(
                    retry_failed=profile["continuation"]["retry_session"],
                    extra_attempts=profile["continuation"]["extra_attempts"],
                )
            await modules[0].run(manifest_path, output,
                                 prebuilt_candidates=root_path(
                                     profile["identity"]["registry"]),
                                 **run_kwargs)
        for parent in profile["parents"]:
            key = f"{parent['task']}/{parent['parent']}"
            work = output / parent["task"] / parent["parent"]
            # Component 6 self-heal: a judgment-failed parent keeps partial
            # slots - verify them against the casualty contract here (the
            # judge wrapper only verifies parents whose judge_checkpoint
            # returned).
            state = guard.state["parents"][key]
            if (failure_family(state.get("failed")) == "judgment"
                    and not state.get("judgment_returned_partial")):
                guard.verify_judgments(work, modules[1])
            guard.verify_run_completion(key, work)
        for parent in profile["parents"]:
            key = f"{parent['task']}/{parent['parent']}"
            guard.verify_run_ledger(key)
        guard.require(guard.gate_max_in_flight
                      <= profile["concurrency"]["effective_send_gate"],
                      "Send gate exceeded the effective concurrency")
        for document in profile["identity"].get("imports") or []:
            key = f"{document['task']}/{document['parent']}"
            task, name = key.split("/", 1)
            verify_imported_unchanged(profile, document, output / task / name)
        # Component 6 terminal state: PARTIAL_COMPLETED_WITH_FAILURES when
        # any parent was skipped by a per-parent failure (review rejection /
        # capture death / judgment infra outage), else the exact baseline
        # COMPLETED_NO_RELAUNCH (zero failures).
        guard.finalize_terminal_status()
        return 0
    except BaseException as error:
        guard.stop(f"Run: {type(error).__name__}")
        raise


# ----------------------------------------------------------------------- cli

def check_summary(profile) -> dict:
    return {
        "status": "OFFLINE_CHECKED_NOT_LAUNCHED",
        "extension_id": profile["extension_id"],
        "identity_policy": profile["identity"]["policy_mode"],
        "judgment_grouping": profile["policy"]["judgment_grouping"],
        "model_calls": 0, "credentials_read": False,
        "parents": {f"{p['task']}/{p['parent']}": {
            "slot_files": len(p["_slots"]),
            "judgment_send_whitelist": p["_whitelist"],
            "imported_slots": p.get("imported_slots") or [],
            "fresh_review_calls": p.get("fresh_review_calls", 0),
            "scenario_channels": {s: sorted(k)
                                  for s, k in p["scenarios_channels"].items()},
            **({"group_send_envelope": len(p["_whitelist"]),
                "rejudge_allowance": p["_rejudge_allowance"]}
               if profile["policy"]["judgment_grouping"] == "grouped" else {})}
            for p in profile["parents"]},
        "limits": expected_acceptance(profile)["limits"],
        "three_way_equality": (
            "prepare-only recompute == origin frozen-batch receipt"
            if profile["identity"]["policy_mode"] == "frozen-continuation"
            else "fresh batch: prepare-only recompute succeeded"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", type=Path, required=True,
                        help="launch profile JSON (see profiles/ and README.md)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true",
                      help="offline validation only; zero calls, zero credentials")
    mode.add_argument("--launch", action="store_true",
                      help="MAIN-only single dispatch (requires --main-acceptance)")
    mode.add_argument("--write-acceptance-template", action="store_true",
                      help="regenerate main-acceptance.template.json from the LIVE "
                           "material pins (run AFTER the materials are built)")
    parser.add_argument("--main-acceptance", type=Path)
    args = parser.parse_args(argv)
    profile = load_profile(args.profile)
    if args.check:
        if args.main_acceptance:
            parser.error("--main-acceptance is only valid with --launch")
        validate_material(profile)
        print(json.dumps(check_summary(profile)))
        return 0
    if args.write_acceptance_template:
        validate_material(profile)
        template = Path(profile["_dir"]) / "main-acceptance.template.json"
        template.write_text(json.dumps(expected_acceptance(profile), indent=2,
                                       ensure_ascii=True, allow_nan=False) + "\n",
                            encoding="utf-8")
        print(json.dumps({"status": "TEMPLATE_WRITTEN", "path": str(template),
                          "note": "regenerate after ANY material re-pin"}))
        return 0
    if args.main_acceptance is None:
        parser.error("--launch requires a new MAIN acceptance record")
    modules = validate_material(profile)
    return asyncio.run(launch(profile, modules, args.main_acceptance))


if __name__ == "__main__":
    raise SystemExit(main())
