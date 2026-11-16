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
     RESERVED_NO_REFUND / STOPPED_NO_REFUND / COMPLETED_NO_RELAUNCH.
     [precedent: v90/v97 Guard claim+reservation; audited in the v86 carson
     report "latches" finding]
  7. Anti-resend: every judgment dispatch must be inside the derived-and-
     pinned send whitelist; imported slots may never re-send; duplicate slot
     identity is refused; an imported review permits zero fresh review calls;
     post-run the ledger must equal the whitelist exactly (one-shot).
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
JUDGMENT_ALIAS = re.compile(r"^judgment-(\d{4})-r([12])-a(\d+)$")
ACQUIRE_ALIAS = re.compile(r"^acquire-(\d{4})$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
POLICY_KEYS = (
    "harness", "base_url", "api_protocol", "transport", "reasoning_effort",
    "max_output_tokens", "max_output_tokens_ceiling", "timeout_seconds",
    "max_attempts", "concurrency", "browser_concurrency", "parent_concurrency",
    "requests_per_minute", "judgment_grouping",
)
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
            or policy["judgment_grouping"] != "single"):
        raise Stopped("Profile policy violates the one-shot frozen semantics")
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
    if not profile.get("parents"):
        raise Stopped("Profile declares no parents")
    for parent in profile["parents"]:
        if ("/" in parent.get("parent", "") or not parent.get("task")
                or not isinstance(parent.get("scenarios_channels"), dict)):
            raise Stopped(f"Malformed parent entry: {parent.get('task')}/{parent.get('parent')}")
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


def derived_send_whitelist(profile, parent):
    """Allowed judgment sends = every planned slot minus the imported slots,
    each dispatched as attempt a1 (one-shot; retry sessions are a deliberate
    non-goal of the baseline - see README). Anti-resend, component 7."""
    imported = set(parent.get("imported_slots") or [])
    planned = {slot for slot, _scenario in planned_jobs(profile, parent)}
    if not imported <= planned:
        raise Stopped(f"{parent['task']}/{parent['parent']}: imported slots outside the "
                      f"frozen plan: {sorted(imported - planned)}")
    return {f"judgment-{slot}-a1" for slot in planned - imported}


def derive_profile(profile) -> dict:
    """Pure derivation (no driver, no actor): attaches to every parent the
    planned slot set, the send whitelist, the frozen acquire timeout and the
    import-stage flags, and recomputes the budget totals. This is the layer
    the guard and the negative tests exercise directly."""
    identity = profile["identity"]
    parents_by_key = {}
    for document in identity.get("imports") or []:
        parents_by_key.setdefault(f"{document['task']}/{document['parent']}", []).append(document)
    totals = {"fresh_review": 0, "judgment_sends": 0, "adaptive": 0, "slots": 0}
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
        parent["_slots"] = sorted(names)
        parent["_whitelist"] = sorted(whitelist)
        parent["_acquire_timeout"] = acquire_timeout
        parent["_review_imported"] = review_imported
        parent["_capture_imported"] = capture_imported
        totals["fresh_review"] += fresh_review
        totals["judgment_sends"] += len(whitelist)
        totals["adaptive"] += sum(adaptive.values())
        totals["slots"] += len(names)
    budget = profile.get("budget", {})
    if budget:
        derived_total = (totals["fresh_review"] + totals["judgment_sends"]
                         + totals["adaptive"])
        if (budget.get("judgment_calls") not in (None, totals["judgment_sends"])
                or budget.get("fresh_review_calls") not in (None, totals["fresh_review"])
                or budget.get("slot_files") not in (None, totals["slots"])
                or budget.get("adaptive_decision_ceiling") not in (None, totals["adaptive"])
                or budget.get("total_model_call_hard_ceiling") not in (None, derived_total)):
            raise Stopped("Profile budget does not equal the derivation "
                          "(fresh reviews + judgment sends + adaptive ceiling)")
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
    pins = fill_pins(profile_pins(profile))
    verify_pins(pins)
    profile["_pins"] = pins
    manifest = read(root_path(profile["identity"]["manifest"]))
    if manifest["policy"] != profile["policy"]:
        raise Stopped("Manifest policy does not equal the profile's frozen policy")
    for document in profile["identity"].get("imports") or []:
        verify_import(profile, document)
    driver, full, scene = load_runner()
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
                                          + totals["adaptive"]),
        "timeout_seconds_review_judgment": profile["policy"]["timeout_seconds"],
        "judgment_concurrency_policy": profile["concurrency"]["policy"],
        "effective_send_gate": profile["concurrency"]["effective_send_gate"],
        "judgments_per_case": 2,
    }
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
        "judgment_send_whitelist": {f"{p['task']}/{p['parent']}": p["_whitelist"]
                                    for p in profile["parents"]},
        "limits": limits,
        "history_not_refunded": True,
        "implicit_resume_or_retry": False,
        "failure_scope": "acquisition_review_capture_or_host_error_not_valid_game_verdict",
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
                "judgment_slots": [], "adaptive_calls": {}, "failed": None,
            }
        self.state = {
            "schema": GUARD_STATE_SCHEMA, "extension_id": profile["extension_id"],
            "identity_policy": profile["identity"]["policy_mode"],
            "launcher_template_sha256": sha(__file__), "status": "RESERVED_NO_REFUND",
            "effective_send_gate": profile["concurrency"]["effective_send_gate"],
            "parents": parents, "call_ledger": [], "first_failure": None,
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
        self.require(state.get("failed") is None,
                     f"{key}: parent already failed; no further calls")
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
                     + totals["adaptive"],
                     "Total model-call hard ceiling reached")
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
            # COMPONENT 7: the send whitelist. Imported slots may never
            # re-send; every dispatch must be an authorized one-shot a1 send.
            self.require(name in set(config["_whitelist"]),
                         f"{key}: {name} is outside the derived judgment send whitelist "
                         f"(imported slots never re-send; only planned a1 sends dispatch)")
            self.require(name not in state["judgment_slots"],
                         f"{key}: duplicate judgment slot identity")
            self.require(len(state["judgment_slots"]) < len(config["_whitelist"]),
                         f"{key}: judgment send ceiling reached")
            scope = kwargs.get("atomic_scope")
            scenario_ids = kwargs.get("scenario_ids")
            self.require(isinstance(scope, tuple) and len(scope) == 2
                         and scenario_ids
                         and scenario_ids[0] in config["scenarios_channels"],
                         f"{key}: judgment scope is not a frozen parent case")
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
        key = self.parent_key(work)
        state = self.state["parents"][key]
        state["review_done"] = True
        if approved is not True:
            state["failed"] = failure
            state["stage"] = "failed"
            self.stop(f"{key}: independent review failed ({failure})")
        else:
            state["stage"] = "capture"
        self.save()

    def mark_capture(self, work, error=None):
        key = self.parent_key(work)
        state = self.state["parents"][key]
        config = self.parent_config(key)
        if error is not None:
            state["failed"] = f"capture_failure:{error}"
            state["stage"] = "failed"
            self.stop(f"{key}: capture failure {error}")
            return
        self.require(state["review_done"], f"{key}: capture before review")
        state["capture_done"] = True
        report, problem = channel_report(Path(work), config)
        state["channel_report"] = report
        if problem is None:
            state["channel_gate"] = True
            state["stage"] = "judgment"
        else:
            state["failed"] = f"channel_gate:{problem}"
            state["stage"] = "failed"
            self.stop(f"{key}: evidence-channel gate refused judgment: {problem}")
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
        self.save()

    def verify_judgments(self, work, full):
        """COMPONENT 2: the three-layer set equivalence - planned slot names
        == slot files on disk == guard ledger slots (T012 v87 fix)."""
        key = self.parent_key(work)
        state = self.state["parents"][key]
        config = self.parent_config(key)
        self.require(state["channel_gate"] is True,
                     f"{key}: judgments without a passed gate")
        expected = set(config["_slots"])
        slot_files = sorted((Path(work) / "slots").glob("*.json"))
        stems = {path.stem for path in slot_files}
        self.require(len(slot_files) == len(stems) == len(expected),
                     f"{key}: expected {len(expected)} slot files, found {len(slot_files)} "
                     f"(planned = scenarios x atomic_checks x 2; the T012 duo v86 "
                     f"atom-case miscount class)")
        self.require(stems == expected,
                     f"{key}: slot file set != planned judgment slots")
        imported = set(config.get("imported_slots") or [])
        ledger_slots = {name.removeprefix("judgment-").removesuffix("-a1")
                        for name in state["judgment_slots"]}
        self.require(ledger_slots == stems - imported,
                     f"{key}: ledger judgment slots != freshly dispatched slot files")
        invocations = set()
        for path in slot_files:
            slot = read(path)
            stem = path.stem
            if stem in imported:
                continue  # byte-imported votes carry their own historical identity
            alias = re.fullmatch(
                r"judgment-(\d{4})-r([12])-a(\d+)-parsed\.json", slot.get("judgment", ""))
            self.require(alias is not None
                         and f"{alias.group(1)}-r{alias.group(2)}" == stem
                         and alias.group(3) == "1"
                         and slot.get("judgment_completed") is True
                         and slot.get("verdict") in {"PASS", "FAIL", "UNKNOWN"}
                         and slot.get("process") == f"judgment-{stem}-a1-process.json",
                         f"{key}: slot {stem} not completed as a one-shot a1 judgment")
            response, validation = full.retained_judgment(work, f"judgment-{stem}-a1")
            self.require(response is not None and validation is not None
                         and validation.get("valid") is True,
                         f"{key}: slot {stem} lacks valid host acceptance")
            invocation_path = str(Path(response.invocation_path).resolve()
                                  if Path(response.invocation_path).is_absolute()
                                  else (Path(work) / response.invocation_path).resolve())
            self.require(invocation_path not in invocations,
                         "repeated invocation identity")
            invocations.add(invocation_path)
        state["judgments_verified"] = len(slot_files)
        self.save()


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
        return runtime

    @wraps(original_judge)
    async def judge(work, frozen, limiter, **kwargs):
        key = guard.parent_key(work)
        guard.require(kwargs == {}
                      and frozen["manifest"]["policy"]["max_attempts"] == 1
                      and frozen["manifest"]["policy"]["judgment_grouping"] == "single",
                      "Judge retry, partial, or grouping override is forbidden")
        guard.require(guard.state["parents"][key]["channel_gate"] is True,
                      f"{key}: judge_checkpoint reached without a passed channel gate")
        try:
            slots = await original_judge(work, frozen, limiter, **kwargs)
        except BaseException as error:
            guard.stop(f"{key}: judge: {type(error).__name__}")
            raise
        guard.verify_judgments(work, full)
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
            "imported_slots": p.get("imported_slots") or []}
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
            await modules[0].run(manifest_path, output,
                                 prebuilt_candidates=root_path(
                                     profile["identity"]["registry"]))
        for parent in profile["parents"]:
            key = f"{parent['task']}/{parent['parent']}"
            status = read(output / parent["task"] / parent["parent"]
                          / "validation-status.json")
            guard.require(status.get("status") == "COMPLETED"
                          and status.get("planned_slots") == len(parent["_slots"])
                          and status.get("completed_slots") == len(parent["_slots"]),
                          f"{key}: incomplete one-shot run")
        ledger = guard.state["call_ledger"]
        for parent in profile["parents"]:
            key = f"{parent['task']}/{parent['parent']}"
            names = [row["name"] for row in ledger if row["parent"] == key]
            judgments = sorted(name for name in names if name.startswith("judgment-"))
            guard.require(names.count("review-1")
                          == parent.get("fresh_review_calls", 0),
                          f"{key}: exactly the authorized review count may dispatch")
            guard.require(judgments == parent["_whitelist"],
                          f"{key}: the dispatched judgments must equal the send "
                          f"whitelist exactly (one-shot; imported slots never re-send)")
        guard.require(guard.gate_max_in_flight
                      <= profile["concurrency"]["effective_send_gate"],
                      "Send gate exceeded the effective concurrency")
        for document in profile["identity"].get("imports") or []:
            key = f"{document['task']}/{document['parent']}"
            task, name = key.split("/", 1)
            verify_imported_unchanged(profile, document, output / task / name)
        guard.state["status"] = "COMPLETED_NO_RELAUNCH"
        guard.save()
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
        "model_calls": 0, "credentials_read": False,
        "parents": {f"{p['task']}/{p['parent']}": {
            "slot_files": len(p["_slots"]),
            "judgment_send_whitelist": p["_whitelist"],
            "imported_slots": p.get("imported_slots") or [],
            "fresh_review_calls": p.get("fresh_review_calls", 0),
            "scenario_channels": {s: sorted(k)
                                  for s, k in p["scenarios_channels"].items()}}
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
