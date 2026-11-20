"""Offline test suite for the HardBench37 shared hardened launcher baseline.

Zero API, zero credentials, read-only against every historical artifact. The
suite covers, in order:

  - the autouse offline+write guard (defect class N5: tests polluting the real
    OUTPUT - the T082 v80 class, eradicated by the v83+-era autouse fixture
    pattern, e.g. preparation-glm-t021-trio-v83-poincare/test_launch_main_once
    .py:30; here extended with a write sandbox),
  - the real offline --check equivalent over the REAL T092 v97 material
    (profiles/t092-v97-example.json binds the frozen v94 batch, the v94
    approved-review import manifest and the v97 channel map),
  - the mandatory components: per-call-type guard, three-layer slot
    equivalence, send-gate semaphore bounds, parameter env pinning, latch,
    acceptance synchronization,
  - the PER-PARENT SELF-HEAL (component 6 amendment, r12-interaction fix):
    an evaluation-point failure skips that parent only - review rejection
    (the v103/v108/v109/v111 first-parent batch kills: 4 of 8 p6 waves
    died while the pool's true defect rate is 20-40%), capture/channel
    death (the v104/v105/v106 kills) and judgment-stage local infra
    outage (judge_checkpoint raises JudgeInfrastructureInterrupted after
    recording per-slot casualties + the unsent queue) - the batch
    continues, skipped envelopes never send, every parent gets a
    traceable terminal (COMPLETED/REVIEW_REJECTED/CAPTURE_FAILED/
    JUDGMENT_FAILED) and the run ends COMPLETED_NO_RELAUNCH (zero
    failures) or PARTIAL_COMPLETED_WITH_FAILURES,
  - THE SIX HISTORICAL DEFECT NEGATIVE REPRODUCTIONS (P0-A acceptance): every
    fixture is the REAL historical layout, referenced by original path, and
    each test proves the template refuses (or, for N1, accepts exactly what
    the defective guard rejected):

    N1  call-type-blind guard ............ GLM v83 launch_main_once.py:437 and
         T092 v94 launch_main_once.py:285 (real frozen v94 plan signature)
    N2  frozen-parent identity deadlock ... duo v88 / T092 v95 / GLM c6x8 v98
         (real v95 rebuilt manifest + real v94 origin receipt; the real-driver
         replay lives in test_realpath_template.py)
    N3  slot-file count error ............ T012 duo v86 launch_main_once.py:331
         (real v86 registry/plan: 1 atom-case -> 2 slot files)
    N4  acceptance sha desync ............ T012 duo v85 (sha=None) and GLM duo
         v87 F2 (stale template after the re-pin chain)
    N5  test pollution of the real OUTPUT  T082 v80 (autouse guard class)
    N6  import-ticket resend outside the
         whitelist ........................ GLM next3 v90 T023_ALLOWED_SENDS
         (real t023-evidence-import-v90.json imported votes)

Run with an interpreter that carries the frozen actor's dependencies (the
T092 v97 preparation venv is known-good):

  ../preparation-minimax-t092-c10-1-v97-poincare/.venv/bin/python \
      -m pytest test_launch_template.py -q
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sys
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import launch_template as T  # noqa: E402

EXAMPLE_PROFILE = HERE / "profiles" / "t092-v97-example.json"

# Real historical layouts (read-only fixtures, cited by the audit document).
V83_LAUNCHER = ROOT / "preparation-glm-t021-trio-v83-poincare" / "launch_main_once.py"
V94_PREP = ROOT / "preparation-minimax-t092-c10-1-v94-poincare"
V94_PLAN = V94_PREP / "candidates" / "candidate-T092-C10-1.json"
V94_LAUNCHER = V94_PREP / "launch_main_once.py"
V94_ORIGIN = ROOT / "output-minimax-t092-c10-1-v94" / "T092" / "C10#1"
V95_PREP = ROOT / "preparation-minimax-t092-c10-1-v95-poincare"
V86_PREP = ROOT / "preparation-minimax-t012-duo-v86-poincare"
V86_LAUNCHER = V86_PREP / "launch_main_once.py"
V90_IMPORT = ROOT / "preparation-glm-next3-v90-poincare" / "t023-evidence-import-v90.json"
V87_NEXT3_PREP = ROOT / "preparation-glm-next3-v87-poincare"
DUO_V97_FROZEN_PARENT = (ROOT / "output-glm-duo-v97" / "T017" / "C6#8"
                         / "frozen-parent.json")


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ------------------------------------------------- autouse guard (class N5)

@pytest.fixture(autouse=True)
def offline_and_write_sandbox(monkeypatch, tmp_path):
    """The v83+ autouse offline fixture, extended with a WRITE SANDBOX: every
    launcher write must stay inside the pytest tmp root or this template
    directory. A test that writes anywhere else - above all into a real
    output-* tree, the T082 v80 pollution class - fails at the write itself.
    """
    monkeypatch.setattr(os, "environ", {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(Path.home()),
        "JUDGE_API_KEY": "OFFLINE_TEST_NOT_A_CREDENTIAL",
    })

    def no_network(*args, **kwargs):
        raise AssertionError("Offline test attempted real networking")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network, raising=False)

    real_write = T.write

    def sandboxed_write(path, value, *, exclusive=False):
        target = Path(path).resolve()
        allowed = (str(tmp_path.resolve()) + os.sep, str(HERE.resolve()) + os.sep)
        if not str(target).startswith(allowed):
            raise AssertionError(
                f"TEST POLLUTION BLOCKED (the T082 v80 class): launch write "
                f"outside the sandbox: {target}")
        return real_write(path, value, exclusive=exclusive)

    monkeypatch.setattr(T, "write", sandboxed_write)

    # The formal output and dispatch reservation of every shipped profile
    # must never exist, before or after any test in this file.
    formal_outputs = []
    for profile_path in sorted((HERE / "profiles").glob("*.json")):
        try:
            name = json.loads(profile_path.read_text())["output_name"]
        except (ValueError, KeyError):
            continue
        formal_outputs.append(ROOT / name)
        formal_outputs.append(ROOT / (name + ".dispatch.json"))
    for path in formal_outputs:
        assert not path.exists(), f"formal output already exists: {path}"
    yield
    for path in formal_outputs:
        assert not path.exists(), f"test polluted the formal output: {path}"


# ------------------------------------------------------------ profile helpers

def load_example_profile():
    return T.load_profile(EXAMPLE_PROFILE)


def write_profile(tmp_path, document) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "profile.json"
    document = {k: v for k, v in document.items() if not k.startswith("_")}
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def make_guard(profile, tmp_path, name="state"):
    state_dir = tmp_path / name
    state_dir.mkdir(parents=True, exist_ok=True)
    return T.Guard(profile, state_dir=state_dir,
                   output_root=tmp_path / "out")


def set_stage(guard, key, **fields):
    guard.state["parents"][key].update(fields)
    return guard.state["parents"][key]


# ------------------------------------------------------------- real --check

def test_real_offline_check_passes_without_claim_or_credentials(capsys):
    """The --check equivalent over the REAL T092 v97 material: the frozen v94
    batch, the v94 approved-review import and the v97 channel map, with the
    v89 three-way identity equality recomputed offline."""
    assert T.main(["--profile", str(EXAMPLE_PROFILE), "--check"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "OFFLINE_CHECKED_NOT_LAUNCHED"
    assert summary["model_calls"] == 0 and summary["credentials_read"] is False
    assert summary["identity_policy"] == "frozen-continuation"
    parent = summary["parents"]["T092/C10#1"]
    assert parent["slot_files"] == 22 and parent["fresh_review_calls"] == 0
    assert len(parent["judgment_send_whitelist"]) == 22
    assert summary["limits"]["acquire_decision_timeout_s"] == 120
    assert summary["limits"]["total_model_call_hard_ceiling"] == 70
    assert summary["three_way_equality"].startswith("prepare-only recompute ==")
    # No claim, no reservation, no output - offline means offline.
    profiles_dir = EXAMPLE_PROFILE.parent
    assert not (profiles_dir / "launch-claim.json").exists()
    assert not (profiles_dir / "launch-state.json").exists()


def test_check_creates_and_fills_pins_without_drift(tmp_path):
    profile = load_example_profile()
    pins = T.fill_pins(T.profile_pins(profile))
    T.verify_pins(pins)
    assert pins[T.root_path(profile["identity"]["manifest"])] == _sha(
        T.root_path(profile["identity"]["manifest"]))
    # The origin receipt pins the SAME manifest bytes (the continuation root).
    receipt = json.loads((ROOT / profile["identity"]["origin_frozen_batch"]).read_text())
    assert receipt["manifest_sha256"] == pins[T.root_path(profile["identity"]["manifest"])]


# ------------------------------------------------------- mandatory components

def test_component_1_differentiated_guard_accepts_real_signatures(tmp_path):
    """acquire -> decision_timeout_s (120, from the REAL frozen v94 plan);
    review/judgment -> policy timeout 1200; harness absolute in both."""
    profile = load_example_profile()
    guard = make_guard(profile, tmp_path)
    key = "T092/C10#1"
    set_stage(guard, key, stage="capture", review_done=True)
    work = guard.work_dir(key)
    harness = profile["policy"]["harness"]
    guard.reserve_call(work, "acquire-0001", harness, 120, {"data": "probe-bytes"})
    guard.reserve_call(work, "acquire-0002", harness, 120, {})
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    guard.reserve_call(work, "judgment-0001-r1-a1", harness, 1200,
                       {"atomic_scope": ("a", "case"),
                        "scenario_ids": ["single_phrase_fill"]})
    ledger = [row["name"] for row in guard.state["call_ledger"]]
    assert ledger == ["acquire-0001", "acquire-0002", "judgment-0001-r1-a1"]
    # The differentiated condition cuts both ways:
    with pytest.raises(T.Stopped, match="Model condition changed"):
        guard.reserve_call(work, "judgment-0002-r1-a1", harness, 120,
                           {"atomic_scope": ("a", "c"), "scenario_ids": ["single_phrase_fill"]})
    guard2 = make_guard(load_example_profile(), tmp_path, "g2")
    set_stage(guard2, key, stage="capture", review_done=True)
    with pytest.raises(T.Stopped, match="Model condition changed"):
        guard2.reserve_call(guard2.work_dir(key), "acquire-0001", harness, 1200, {})


def test_component_2_three_layer_slot_equivalence(tmp_path):
    profile = load_example_profile()
    parent = profile["parents"][0]
    jobs = T.planned_jobs(profile, parent)
    names = {slot for slot, _scenario in jobs}
    atom_cases = len(jobs) // 2
    # Layer 1: the derivation from the REAL frozen registry plan.
    assert atom_cases == 11 and len(names) == atom_cases * 2 == 22
    # Layer 2: the profile budget pin equals the derivation.
    assert profile["_totals"]["slots"] == 22
    assert profile["_totals"]["judgment_sends"] == 22
    # Layer 3: the on-disk slot file layer - simulated with 22 stems, the
    # equality the guard's verify_judgments enforces (ledger == files == plan).
    stems = {f"{index:04d}-r{repeat}" for index in range(1, 12) for repeat in (1, 2)}
    assert stems == names
    assert len(stems) == profile["_totals"]["slots"]


def test_component_5_send_gate_semaphore_bounds(tmp_path):
    profile = load_example_profile()
    gate = profile["concurrency"]["effective_send_gate"]
    guard = make_guard(profile, tmp_path)

    async def worker(index, results):
        async def invoke(value):
            await asyncio.sleep(0.05)
            return value
        results[index] = await guard.send_gated(invoke, index)

    async def main():
        results = {}
        await asyncio.gather(*(worker(i, results) for i in range(gate * 3)))
        return results

    results = asyncio.run(main())
    assert len(results) == gate * 3
    assert guard.gate_max_in_flight <= gate
    assert guard.gate_max_in_flight == gate  # the gate actually binds


def test_component_4_parameter_env_pinning(tmp_path):
    profile = load_example_profile()
    env = {}
    pinned = T.pin_parameter_env(profile, env)
    assert pinned == {"JUDGE_API_PROTOCOL": "anthropic",
                      "JUDGE_REASONING_EFFORT": "high",
                      "JUDGE_MAX_OUTPUT_TOKENS": "65536"}
    # A contradictory pre-existing value is the T092 v97 loud stop.
    with pytest.raises(T.Stopped, match="contradicts the frozen policy"):
        T.pin_parameter_env(profile, {"JUDGE_MAX_OUTPUT_TOKENS": "32768"})
    # An agreeing value is a no-op setdefault.
    T.pin_parameter_env(profile, {"JUDGE_MAX_OUTPUT_TOKENS": "65536"})
    assert env["JUDGE_MAX_OUTPUT_TOKENS"] == "65536"


def test_component_6_latch(tmp_path):
    profile = load_example_profile()
    guard = make_guard(profile, tmp_path)
    claim = tmp_path / "state" / "launch-claim.json"
    assert claim.is_file()
    # A second claim in the same state dir is refused (exclusive os.link).
    with pytest.raises(T.Stopped, match="Refusing to overwrite"):
        make_guard(profile, tmp_path)
    # The first-failure latch forbids any further call.
    guard.stop("synthetic first failure")
    assert guard.state["status"] == "STOPPED_NO_REFUND"
    key = "T092/C10#1"
    set_stage(guard, key, stage="capture", review_done=True)
    with pytest.raises(T.Stopped, match="Run already stopped"):
        guard.reserve_call(guard.work_dir(key), "acquire-0001",
                           profile["policy"]["harness"], 120, {})
    assert (tmp_path / "state" / "launch-state.json").is_file()


def test_component_3_acceptance_synchronization_roundtrip(tmp_path):
    profile = load_example_profile()
    T.fill_pins(T.profile_pins(profile))
    profile["_dir"] = str(tmp_path)
    document = T.expected_acceptance(profile)
    # Every sha is a live, filled 64-hex digest - sha=None is unrepresentable.
    assert document["manifest_sha256"] == _sha(T.root_path(profile["identity"]["manifest"]))
    acceptance = tmp_path / "main-acceptance.json"
    acceptance.write_text(json.dumps(document, indent=2), encoding="utf-8")
    assert T.validate_acceptance(profile, acceptance)["accepted"] is True


# ================================================== the six defect classes

# ------------------------------------------- N1: call-type-blind guard
def test_n1_blind_guard_replay_on_real_v94_signature(tmp_path):
    """The REAL frozen v94 plan's adaptive signature must kill the historical
    blind condition (GLM v83 launch_main_once.py:437; T092 v94
    launch_main_once.py:285 - both demanded timeout==1200 from acquire calls)
    and pass the template's differentiated guard live."""
    plan = json.loads(V94_PLAN.read_text())
    adaptive = [s for s in plan["scenarios"] if s.get("acquisition_mode") == "adaptive"]
    assert adaptive, "the real v94 plan carries adaptive scenarios"
    timeouts = {s["adaptive_policy"]["decision_timeout_s"] for s in adaptive}
    assert timeouts == {120}  # the frozen uniform decision timeout (cap 180)
    manifest = json.loads((V94_PREP / "manifest-minimax-t092-c10-1-v94.json").read_text())
    harness = manifest["policy"]["harness"]
    policy_timeout = manifest["policy"]["timeout_seconds"]

    # The historical blind condition, verbatim semantics (one timeout for all
    # call types: harness AND timeout==1200, else "Model condition changed"):
    def blind_guard(name: str, timeout: int) -> None:
        assert harness == harness and timeout == policy_timeout, \
            "Model condition changed"

    with pytest.raises(AssertionError, match="Model condition changed"):
        blind_guard("acquire-0001", 120)  # what killed v94 live
    # The v94 death receipt is real and pinned in the origin status:
    status = json.loads((V94_ORIGIN / "validation-status.json").read_text())
    assert status["error"] == "invalid_scene_attempt: capture: Model condition changed"

    # The template accepts exactly that signature, live:
    profile = load_example_profile()
    guard = make_guard(profile, tmp_path)
    key = "T092/C10#1"
    set_stage(guard, key, stage="capture", review_done=True)
    guard.reserve_call(guard.work_dir(key), "acquire-0001", harness, 120,
                       {"data_only": True})
    assert guard.state["call_ledger"] == [{"parent": key, "name": "acquire-0001"}]


# --------------------------------- N2: frozen-parent identity deadlock
def test_n2a_rebuilt_manifest_with_foreign_origin_pins_is_refused(tmp_path):
    """duo v88 / T092 v95 class: a REBUILT manifest (the real v95 files) mixed
    with the v94 origin pins is refused at profile load - sha equality."""
    profile = json.loads(EXAMPLE_PROFILE.read_text())
    profile["identity"]["manifest"] = str(
        V95_PREP / "manifest-minimax-t092-c10-1-v95.json")
    # origin_manifest_sha256 stays the v94 pin -> the rebuilt bytes differ.
    with pytest.raises(T.Stopped, match="must reuse the ORIGINAL batch"):
        T.load_profile(write_profile(tmp_path, profile))


def test_n2b_self_consistent_rebuilt_batch_fails_the_three_way_equality(tmp_path):
    """c6x8 v98 class: even a SELF-CONSISTENT rebuilt manifest/registry pair
    (the real v95 bytes, correctly pinned to themselves) cannot continue the
    v94 frozen batch - the offline prepare-only recompute of the batch
    identity does not equal the origin frozen-batch receipt, so the template
    refuses pre-dispatch instead of dying at the driver's
    'Frozen parent changed' check."""
    manifest = V95_PREP / "manifest-minimax-t092-c10-1-v95.json"
    registry = V95_PREP / "registry-minimax-t092-c10-1-v95.json"
    v94_policy = json.loads(
        (V94_PREP / "manifest-minimax-t092-c10-1-v94.json").read_text())["policy"]
    document = {
        "schema": T.PROFILE_SCHEMA,
        "extension_id": "n2b-v95-rebuilt-replay",
        "output_name": "output-n2b-replay",
        "policy": v94_policy,
        "identity": {
            "policy_mode": "frozen-continuation",
            "manifest": str(manifest), "registry": str(registry),
            "origin_frozen_batch": "output-minimax-t092-c10-1-v94/frozen-batch.json",
            "origin_manifest_sha256": _sha(manifest),
            "origin_registry_sha256": _sha(registry),
        },
        "parents": [{
            "task": "T092", "parent": "C10#1",
            "scenarios_channels": load_example_profile()["parents"][0]["scenarios_channels"],
            "imported_slots": [], "fresh_review_calls": 1,
        }],
        "guard": {"acquire_decision_timeout_s": 120},
        "concurrency": {"policy": v94_policy["concurrency"], "effective_send_gate": 4},
    }
    profile = T.load_profile(write_profile(tmp_path, document))
    with pytest.raises(T.Stopped, match="does NOT equal the origin frozen-batch receipt"):
        T.validate_material(profile, scratch_root=tmp_path / "scratch")


def test_n2c_import_origin_binding_wrong_batch_is_refused(tmp_path):
    """An import origin whose frozen-parent identity pins a DIFFERENT batch
    manifest than the one dispatched can only deadlock at the driver's
    'Frozen parent changed' check; the template refuses it at verify_import,
    before any byte-walking. Real batch: the GLM duo v97 manifest/registry;
    real foreign origin tree: the v94 T092/C10#1 output (its frozen-parent
    binds the v94 MiniMax batch)."""
    manifest = ROOT / "preparation-glm-duo-v97-poincare" / "manifest-glm-duo-v97.json"
    registry = ROOT / "preparation-glm-duo-v97-poincare" / "registry-glm-duo-v97.json"
    policy = json.loads(manifest.read_text())["policy"]
    (tmp_path / "imp.json").write_text(json.dumps({
        "schema": "n2c-synthetic-import",
        "include": {"plan.json": _sha(V94_ORIGIN / "plan.json")},
        "excluded_capture_state": []}) + "\n")
    document = {
        "schema": T.PROFILE_SCHEMA, "extension_id": "n2c-foreign-origin",
        "output_name": "output-n2c-replay", "policy": policy,
        "identity": {
            "policy_mode": "frozen-continuation",
            "manifest": str(manifest), "registry": str(registry),
            "origin_frozen_batch": "output-glm-duo-v97/frozen-batch.json",
            "origin_manifest_sha256": _sha(manifest),
            "origin_registry_sha256": _sha(registry),
            "imports": [{"kind": "review", "manifest": str(tmp_path / "imp.json"),
                         "origin": str(V94_ORIGIN), "task": "T017", "parent": "C6#8"}],
        },
        "parents": [{"task": "T017", "parent": "C6#8",
                     "scenarios_channels": {"c6_8_combat_three_races": ["state", "event", "image"],
                                            "c6_8_race2_weapon_pickup_drop": ["state", "image"]},
                     "imported_slots": [], "fresh_review_calls": 0}],
        "concurrency": {"policy": policy["concurrency"], "effective_send_gate": 2},
    }
    loaded = T.load_profile(write_profile(tmp_path, document))
    with pytest.raises(T.Stopped, match="does not bind the reused frozen batch"):
        T.verify_import(loaded, loaded["identity"]["imports"][0])


# ------------------------------------------ N3: slot-file count error
def test_n3_t012_v86_slot_count_replay(tmp_path):
    """The REAL T012 duo v86 layout: one frozen atom-case per parent expands
    to TWO slot files (x2 independent repeats); v86 pinned the atom-case count
    (slots: 1) and its verify demanded 1 file - the run found 2. The template
    derives scenarios x atomic_checks x 2 and refuses any other pin."""
    registry = V86_PREP / "registry-minimax2-t012-duo-v86.json"
    rows = json.loads(registry.read_text())["candidates"]
    row = next(r for r in rows if r["parent_id"] == "H09")
    plan = json.loads(Path(row["plan_path"]).read_text())
    assert sum(len(s.get("atomic_checks") or []) for s in plan["scenarios"]) == 1

    # The historical mistake, pinned in the real v86 launcher source:
    source = V86_LAUNCHER.read_text()
    assert re.search(r'"H09": \{"slots": 1,', source), (
        "the real v86 layout pinned slots=1 for H09 (atom-case count, not files)")
    v86_line = source.splitlines()[330]  # launch_main_once.py:331
    assert "len(slot_files) == PARENTS[parent][\"slots\"]" in v86_line

    policy = json.loads((V86_PREP / "manifest-minimax2-t012-duo-v86.json")
                        .read_text())["policy"]
    channels = {"h09_islet_block": ["state", "image"]}
    base = {
        "schema": T.PROFILE_SCHEMA, "extension_id": "n3-v86-replay",
        "output_name": "output-n3-replay", "policy": policy,
        "identity": {"policy_mode": "fresh",
                     "manifest": str(tmp_path / "m.json"),
                     "registry": str(tmp_path / "r.json")},
        "parents": [{"task": "T012", "parent": "H09",
                     "scenarios_channels": channels,
                     "imported_slots": [], "fresh_review_calls": 1}],
        "concurrency": {"policy": policy["concurrency"], "effective_send_gate": 2},
    }
    # A synthetic fresh-batch manifest/registry carrying the REAL v86 plan.
    (tmp_path / "m.json").write_text(json.dumps(
        {"schema": "n3", "tasks": [{"id": "T012", "parent_ids": ["H09"]}],
         "policy": policy}) + "\n")
    (tmp_path / "r.json").write_text(json.dumps(
        {"schema": "n3", "candidates": [row]}) + "\n")

    # Correct derivation: 1 atom-case x 2 repeats = 2 slot files.
    derived = T.load_profile(write_profile(tmp_path, base))
    assert derived["parents"][0]["_slots"] == ["0001-r1", "0001-r2"]
    assert derived["_totals"]["slots"] == 2

    # The v86 mistake (pinning the atom-case count as the file count) is
    # refused by the budget-equivalence derivation:
    mistaken = json.loads(json.dumps(base))
    mistaken["budget"] = {"slot_files": 1, "judgment_calls": 2,
                          "fresh_review_calls": 1, "adaptive_decision_ceiling": 0,
                          "total_model_call_hard_ceiling": 3}
    with pytest.raises(T.Stopped, match="budget does not equal the derivation"):
        T.load_profile(write_profile(tmp_path, mistaken))  # same dir as m/r.json

    # And the guard's verify layer would demand exactly the 2 planned files:
    guard = make_guard(derived, tmp_path)
    key = "T012/H09"
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    guard.state["parents"][key]["judgment_slots"] = [
        "judgment-0001-r1-a1", "judgment-0001-r2-a1"]
    slots_dir = tmp_path / "out" / "T012" / "H09" / "slots"
    slots_dir.mkdir(parents=True)
    for stem in ("0001-r1", "0001-r2"):
        (slots_dir / f"{stem}.json").write_text("{}")
    # the file layer equals the plan (2 files); with only ONE file present the
    # same equality fails - i.e. the v86 expectation (1) can never hold.
    stems = {p.stem for p in slots_dir.glob("*.json")}
    assert stems == set(derived["parents"][0]["_slots"]) and len(stems) == 2


# --------------------------------------- N4: acceptance sha desync
def test_n4_acceptance_sha_desync_both_ways(tmp_path):
    profile = load_example_profile()
    T.fill_pins(T.profile_pins(profile))
    profile["_dir"] = str(tmp_path)
    document = T.expected_acceptance(profile)

    # (a) the T012 duo v85 class: a sha written BEFORE the material existed
    # (None) is refused by the field walk, with the class named.
    v85_style = json.loads(json.dumps(document))
    v85_style["manifest_sha256"] = None
    acceptance = tmp_path / "main-acceptance.json"
    acceptance.write_text(json.dumps(v85_style), encoding="utf-8")
    with pytest.raises(T.Stopped, match="T012 duo v85 sha=None class"):
        T.validate_acceptance(profile, acceptance)

    # (b) the GLM duo v87 F2 class: a STALE sha (the re-pin chain moved the
    # material, the template was not regenerated).
    stale = json.loads(json.dumps(document))
    stale["manifest_sha256"] = stale["registry_sha256"]
    acceptance.write_text(json.dumps(stale), encoding="utf-8")
    with pytest.raises(T.Stopped, match="GLM duo v87 F2 class"):
        T.validate_acceptance(profile, acceptance)

    # The synchronized expectation itself never emits a non-hex sha.
    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k.endswith("_sha256"):
                    assert isinstance(v, str) and T.HEX64.fullmatch(v), (k, v)
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)
    walk(T.expected_acceptance(profile))


# -------------------------------- N5: test pollution of the real OUTPUT
def test_n5_polluting_write_into_real_output_is_blocked(tmp_path):
    """The T082 v80 class: a test writing into the formal output tree. The
    autouse write sandbox refuses at the write itself, and the formal output
    still does not exist afterwards (the fixture asserts it again)."""
    profile = load_example_profile()
    formal = T.ROOT / profile["output_name"]
    with pytest.raises(AssertionError, match="TEST POLLUTION BLOCKED"):
        T.write(formal / "progress.json", {"status": "RUNNING"})
    assert not formal.exists()
    # Guard state writes stay legal inside the sandbox:
    make_guard(profile, tmp_path)
    assert (tmp_path / "state" / "launch-claim.json").is_file()


# --------------------- N6: import-ticket resend outside the whitelist
def test_n6_import_ticket_resend_outside_whitelist(tmp_path):
    """The REAL v90 T023 recovery layout, replayed: the frozen v87 batch
    (manifest+registry reused, pinned to the real v87 output receipt), the
    real v89 T023 origin and the real t023-evidence-import-v90.json - whose
    imported valid votes are 0001-r1 and 0002-r1. No send outside the derived
    whitelist may dispatch: an imported slot never re-sends, and a retry
    attempt (a2+, the nested-retry sends v90 authorized) is outside the
    baseline's one-shot a1 whitelist (retry sessions are a documented
    non-goal of the baseline - a v90-style launcher extends the whitelist
    deliberately, never by accident)."""
    v90 = json.loads(V90_IMPORT.read_text())
    imported = sorted(v90["imported_valid_votes"])
    assert imported == ["0001-r1", "0002-r1"]
    manifest = V87_NEXT3_PREP / "manifest-glm-next3-v87.json"
    registry = V87_NEXT3_PREP / "registry-glm-next3-v87.json"
    policy = json.loads(manifest.read_text())["policy"]
    document = {
        "schema": T.PROFILE_SCHEMA, "extension_id": "n6-v90-replay",
        "output_name": "output-n6-replay", "policy": policy,
        "identity": {
            "policy_mode": "frozen-continuation",
            "manifest": str(manifest), "registry": str(registry),
            "origin_frozen_batch": "output-glm-next3-v87/frozen-batch.json",
            "origin_manifest_sha256": _sha(manifest),
            "origin_registry_sha256": _sha(registry),
            "imports": [{"kind": "evidence", "manifest": str(V90_IMPORT),
                         "origin": str(ROOT / "output-glm-next3-v89" / "T023" / "C7#3"),
                         "task": "T023", "parent": "C7#3"}],
        },
        "parents": [{"task": "T023", "parent": "C7#3",
                     "scenarios_channels": {"c7-3-reset-side-effects": ["state", "image"]},
                     "imported_slots": imported, "fresh_review_calls": 0}],
        "concurrency": {"policy": policy["concurrency"], "effective_send_gate": 2},
    }
    profile = T.load_profile(write_profile(tmp_path, document))
    whitelist = profile["parents"][0]["_whitelist"]
    planned = profile["parents"][0]["_slots"]
    assert len(planned) == 12 and len(whitelist) == 10  # 12 slots - 2 imported
    assert "judgment-0001-r1-a1" not in whitelist  # imported: never re-sends
    assert "judgment-0003-r1-a1" in whitelist

    key = "T023/C7#3"
    harness, timeout = policy["harness"], policy["timeout_seconds"]
    kwargs = {"atomic_scope": ("a", "c"), "scenario_ids": ["c7-3-reset-side-effects"]}

    def fresh_guard(name):
        guard = make_guard(profile, tmp_path, name)
        set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
        return guard

    # Re-sending an IMPORTED vote slot is refused (the whitelist rule); each
    # refusal latches the guard, so every case gets a fresh one:
    g1 = fresh_guard("g1")
    with pytest.raises(T.Stopped, match="outside the derived judgment send whitelist"):
        g1.reserve_call(g1.work_dir(key), "judgment-0001-r1-a1", harness, timeout, kwargs)
    # A retry attempt is outside the one-shot a1 whitelist:
    g2 = fresh_guard("g2")
    with pytest.raises(T.Stopped, match="outside the derived judgment send whitelist"):
        g2.reserve_call(g2.work_dir(key), "judgment-0003-r1-a2", harness, timeout, kwargs)
    # An authorized send passes, and cannot repeat (duplicate identity):
    g3 = fresh_guard("g3")
    g3.reserve_call(g3.work_dir(key), "judgment-0003-r1-a1", harness, timeout, kwargs)
    with pytest.raises(T.Stopped, match="duplicate judgment slot identity"):
        g3.reserve_call(g3.work_dir(key), "judgment-0003-r1-a1", harness, timeout, kwargs)


def test_component_7_post_run_ledger_must_equal_whitelist(tmp_path):
    profile = load_example_profile()
    guard = make_guard(profile, tmp_path)
    key = "T092/C10#1"
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    work = guard.work_dir(key)
    harness, timeout = profile["policy"]["harness"], profile["policy"]["timeout_seconds"]
    kwargs = {"atomic_scope": ("a", "c"), "scenario_ids": ["single_phrase_fill"]}
    for name in profile["parents"][0]["_whitelist"]:
        guard.reserve_call(work, name, harness, timeout, kwargs)
    dispatched = sorted(row["name"] for row in guard.state["call_ledger"])
    assert dispatched == profile["parents"][0]["_whitelist"]
    # post-run: a foreign name trips the whitelist rule; the consumed
    # identity trips the duplicate rule - either way nothing dispatches twice
    with pytest.raises(T.Stopped, match="outside the derived judgment send whitelist"):
        guard.reserve_call(work, "judgment-0099-r1-a1", harness, timeout, kwargs)
    # and a malformed alias falls to the catch-all refusal:
    with pytest.raises(T.Stopped, match="unexpected model call"):
        guard2_res = make_guard(profile, tmp_path, "g3")
        set_stage(guard2_res, key, stage="judgment", capture_done=True, channel_gate=True)
        guard2_res.reserve_call(guard2_res.work_dir(key), "judgment-0099-r9-a9",
                                harness, timeout, kwargs)
    guard2 = make_guard(profile, tmp_path, "g2")
    set_stage(guard2, key, stage="judgment", capture_done=True, channel_gate=True)
    for name in profile["parents"][0]["_whitelist"]:
        guard2.reserve_call(work, name, harness, timeout, kwargs)
    with pytest.raises(T.Stopped, match="duplicate judgment slot identity"):
        guard2.reserve_call(work, "judgment-0001-r1-a1", harness, timeout, kwargs)


def test_total_call_hard_ceiling_latches(tmp_path):
    """The TOTAL ceiling check precedes every per-type rule: once the ledger
    holds fresh_review + judgment_sends + adaptive entries, ANY further model
    call - even a correctly-signed one - is refused."""
    profile = load_example_profile()
    profile["_totals"] = {"fresh_review": 1, "judgment_sends": 0,
                          "adaptive": 0, "slots": 22}
    guard = make_guard(profile, tmp_path)
    key = "T092/C10#1"
    set_stage(guard, key, stage="review", review_done=False, review_imported=False)
    work = guard.work_dir(key)
    harness, timeout = profile["policy"]["harness"], profile["policy"]["timeout_seconds"]
    guard.reserve_call(work, "review-1", harness, timeout, {})  # the one allowed call
    with pytest.raises(T.Stopped, match="Total model-call hard ceiling reached"):
        guard.reserve_call(work, "review-1", harness, timeout, {})
    assert guard.state["status"] == "STOPPED_NO_REFUND"


# ================================================ component 9: trigger gate

REAL_V97_OFFLINE_RUNTIME = (ROOT / "preparation-minimax-t092-c10-1-v97-poincare"
                            / "offline-runs" / "T092-C10-1-20" / "runtime.json")


def test_trigger_gate_passes_the_real_v97_captured_evidence():
    """Real-material anchor: the completed T092 v97 offline capture (11
    scenarios, real action trajectories / readiness snapshots / observe
    projections, including publication-wait readiness whose initial_result
    is false) passes the trigger gate with zero false gating."""
    profile = load_example_profile()
    report, problems = T.trigger_report(REAL_V97_OFFLINE_RUNTIME.parent,
                                        profile["parents"][0])
    assert problems is None
    assert set(report) == set(profile["parents"][0]["scenarios_channels"])
    assert all(evidence == {"actions_covered": True, "ready_snapshot": True,
                            "observe_projection": True}
               for evidence in report.values())


def _press(key, x=640.0, y=360.0):
    return {"kind": "press", "key": key, "x": x, "y": y, "ms": 200,
            "button": "left", "dx": 0.0, "dy": 0.0, "until_js": None}


def _triggered_row(scenario, *, actions, adaptive=False, ready=True, observe=True):
    """A runtime.json capture row in the REAL frozen schema (T105 H11/v97
    offline-run layout): action entries carry the executed action dict,
    preparation carries the validated readiness snapshot, events carry the
    observe-js projection states."""
    row = {
        "id": scenario, "actions": [
            {"action_index": index, "action": action, "input_edges": []}
            for index, action in enumerate(actions)],
        "events": ([{"stage": "prepared", "action": None, "t_ms": 1,
                     "state": {"phase": "ready"}},
                    {"stage": "action", "action_index": 0, "t_ms": 2,
                     "state": {"phase": "running"}}] if observe else
                   [{"stage": "prepared", "action": None, "t_ms": 1, "state": None}]),
        "preparation": ({"expression": "null", "validated": True,
                         "readiness": {"initial_result": True, "checks": 1,
                                       "timeout_ms": 1000}} if ready else
                        {"expression": "null", "validated": False,
                         "ready_result": False,
                         "readiness": {"initial_result": False, "checks": 1}}),
    }
    if adaptive:
        row["acquisition_mode"] = "adaptive"
    return row


TRIG_SCENARIOS = {
    "trig_ok": {"actions": [_press("V"), _press("Enter")], "adaptive": False,
                "row": lambda: _triggered_row(
                    "trig_ok", actions=[_press("V"), _press("Enter")])},
    "trig_dead": {"actions": [_press("V")], "adaptive": False,
                  "row": lambda: {"id": "trig_dead", "actions": [], "events": []}},
    "trig_partial": {"actions": [_press("V")], "adaptive": False,
                     "row": lambda: _triggered_row(
                         "trig_partial", actions=[_press("V")], observe=False)},
    "adaptive_ok": {"actions": [], "adaptive": True,
                    "row": lambda: _triggered_row(
                         "adaptive_ok", actions=[_press("J")], adaptive=True)},
    "adaptive_dead": {"actions": [], "adaptive": True,
                      "row": lambda: _triggered_row(
                          "adaptive_dead", actions=[], adaptive=True)},
    "src_only": {"actions": [], "adaptive": False,
                 "row": lambda: {"id": "src_only", "actions": [],
                                 "events": [], "acquisition_mode": "source"}},
}


def make_trigger_profile(tmp_path, grouping="single"):
    """A synthetic fresh-mode profile whose frozen plan carries the six
    trigger-gate scenario shapes (fixed/adaptive x triggered/dead/partial +
    a source-evidenced row)."""
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    scenarios = []
    for name, shape in TRIG_SCENARIOS.items():
        scenario = {"id": name, "criterion_id": "H91", "goal": f"goal {name}",
                    "tests": "tests", "dimension": "FUNCTIONAL", "depends_on": [],
                    "transport": "http",
                    "atomic_checks": [{"atom_id": f"H91.a.{name}", "case_id": "case-1",
                                       "criterion_id": "H91", "prerequisites": [],
                                       "trigger_phase": "action"}],
                    "actions": shape["actions"]}
        if shape["adaptive"]:
            scenario["acquisition_mode"] = "adaptive"
            scenario["adaptive_policy"] = {"max_decisions": 4, "decision_timeout_s": 60}
        scenarios.append(scenario)
    plan = {"version": 1, "summary": {}, "unplannable": [], "insertions": [],
            "scenarios": scenarios}
    policy = T.read(EXAMPLE_PROFILE)["policy"]
    policy["judgment_grouping"] = grouping
    (tmp_path / "plan.json").write_text(json.dumps(plan) + "\n")
    (tmp_path / "m.json").write_text(json.dumps(
        {"schema": "trig", "tasks": [{"id": "T900", "parent_ids": ["H91"]}],
         "policy": policy}) + "\n")
    (tmp_path / "r.json").write_text(json.dumps(
        {"schema": "trig", "candidates": [
            {"task_id": "T900", "parent_id": "H91",
             "plan_path": str(tmp_path / "plan.json")}]}) + "\n")
    document = {
        "schema": T.PROFILE_SCHEMA, "extension_id": f"trig-gate-{grouping}",
        "output_name": f"output-trig-gate-{grouping}",
        "policy": policy,
        "identity": {"policy_mode": "fresh",
                     "manifest": str(tmp_path / "m.json"),
                     "registry": str(tmp_path / "r.json")},
        "parents": [{"task": "T900", "parent": "H91",
                     "scenarios_channels": {
                         "trig_ok": ["state"], "trig_dead": [], "trig_partial": [],
                         "adaptive_ok": ["state"], "adaptive_dead": ["state"],
                         "src_only": []},
                     "imported_slots": [], "fresh_review_calls": 1}],
        "concurrency": {"policy": policy["concurrency"], "effective_send_gate": 2},
    }
    return T.load_profile(write_profile(tmp_path, document))


def write_trigger_runtime(work: Path, rows):
    work.mkdir(parents=True, exist_ok=True)
    (work / "runtime.json").write_text(json.dumps(rows) + "\n")


def test_trigger_report_distinguishes_the_three_states(tmp_path):
    """Synthetic runtime, three states: every-scenario-triggered produces no
    problems; a dead scenario misses ALL three traces; a partial scenario
    misses exactly the observe projection; source rows pass by source proof;
    a dead adaptive scenario misses its trajectory."""
    profile = make_trigger_profile(tmp_path)
    parent = profile["parents"][0]
    work = tmp_path / "w"
    write_trigger_runtime(work, [TRIG_SCENARIOS[name]["row"]()
                                 for name in TRIG_SCENARIOS])
    report, problems = T.trigger_report(work, parent)
    assert problems is not None and sorted(problems) == [
        "adaptive_dead", "trig_dead", "trig_partial"]
    assert report["trig_ok"] == {"actions_covered": True, "ready_snapshot": True,
                                 "observe_projection": True}
    assert report["adaptive_ok"]["actions_covered"] is True
    assert report["adaptive_dead"]["actions_covered"] is False
    assert report["trig_partial"] == {"actions_covered": True, "ready_snapshot": True,
                                      "observe_projection": False}
    assert report["trig_dead"] == {"actions_covered": False, "ready_snapshot": False,
                                   "observe_projection": False}
    assert report["src_only"] == {"source_evidenced": True}
    assert "observe_projection" in problems["trig_partial"]
    # A missing runtime.json gates EVERY scenario (its own reason, no crash).
    report, problems = T.trigger_report(tmp_path / "empty", parent)
    assert problems == {name: "capture runtime.json is missing"
                        for name in TRIG_SCENARIOS}
    # Plan action coverage is an in-order subsequence with numeric coercion
    # (the plan pins 640.0, the runtime records 640) and extra native inputs
    # may interleave.
    rows = [TRIG_SCENARIOS[name]["row"]() for name in TRIG_SCENARIOS]
    rows[0] = _triggered_row("trig_ok", actions=[_press("X", x=640), _press("Z"),
                                                 _press("V"), _press("Enter")])
    write_trigger_runtime(tmp_path / "w2", rows)
    report, problems = T.trigger_report(tmp_path / "w2", parent)
    assert report["trig_ok"]["actions_covered"] is True
    assert problems is not None and "trig_ok" not in problems
    # Reordered coverage fails.
    rows[0] = _triggered_row("trig_ok", actions=[_press("Enter"), _press("V")])
    write_trigger_runtime(tmp_path / "w3", rows)
    report, _ = T.trigger_report(tmp_path / "w3", parent)
    assert report["trig_ok"]["actions_covered"] is False


def test_trigger_gate_marks_slots_and_never_latches(tmp_path):
    """apply_trigger_gate writes the UNKNOWN-with-reason slot files through
    the driver's preflight_error skip contract, records the audit in the
    guard state, and NEVER stops the batch - the run stays
    RESERVED_NO_REFUND with no first failure."""
    profile = make_trigger_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    work = guard.work_dir(key)
    write_trigger_runtime(work, [TRIG_SCENARIOS[name]["row"]()
                                 for name in TRIG_SCENARIOS])
    gated = guard.apply_trigger_gate(key)
    assert gated == ["adaptive_dead", "trig_dead", "trig_partial"]
    state = guard.state["parents"][key]
    assert state["trigger_report"] and state["trigger_problems"]["trig_dead"]
    # Every gated scenario's slots are pre-written with the marker contract.
    bindings = profile["parents"][0]["_slot_bindings"]
    gated_stems = sorted(stem for stem, binding in bindings.items()
                         if binding["scenario_id"] in set(gated))
    assert state["not_triggered_slots"] == gated_stems == [
        f"{index:04d}-r{repeat}" for index in (2, 3, 5) for repeat in (1, 2)]
    for stem in gated_stems:
        slot = json.loads((work / "slots" / f"{stem}.json").read_text())
        binding = bindings[stem]
        assert (slot["atom_id"], slot["case_id"], slot["scenario_id"], slot["repeat"]
                ) == (binding["atom_id"], binding["case_id"],
                      binding["scenario_id"], binding["repeat"])
        assert slot["verdict"] == "UNKNOWN" and slot["judgment_completed"] is False
        assert slot["preflight_error"].startswith("not_triggered:")
        assert slot["first_attempt"] == {"valid": False}
    # Triggered scenarios' slots are untouched (no file yet).
    assert not (work / "slots" / "0001-r1.json").exists()
    # Conservative: the batch is NOT stopped and nothing latched.
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    assert guard.state["first_failure"] is None
    # The launch-state audit artifact exists beside channel_report semantics.
    assert (tmp_path / "state" / "launch-state.json").is_file()
    saved = json.loads((tmp_path / "state" / "launch-state.json").read_text())
    assert saved["parents"][key]["not_triggered"] == gated


def test_not_triggered_send_refusal_is_non_latching(tmp_path):
    """A judgment send for a gated scenario raises NotTriggered (a ValueError
    the frozen driver records per-attempt as UNKNOWN-with-reason) WITHOUT
    latching: the guard stays live and the very next authorized send for a
    triggered scenario still reserves."""
    profile = make_trigger_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    work = guard.work_dir(key)
    write_trigger_runtime(work, [TRIG_SCENARIOS[name]["row"]()
                                 for name in TRIG_SCENARIOS])
    guard.apply_trigger_gate(key)
    harness = profile["policy"]["harness"]
    timeout = profile["policy"]["timeout_seconds"]
    with pytest.raises(T.NotTriggered, match="no trigger trace"):
        guard.reserve_call(work, "judgment-0002-r1-a1", harness, timeout,
                           {"atomic_scope": ("H91.a.trig_dead", "case-1"),
                            "scenario_ids": ["trig_dead"]})
    # Non-latching: no stop, no ledger entry, no first failure.
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    assert guard.state["first_failure"] is None
    assert guard.state["call_ledger"] == []
    # The batch continues: a triggered scenario's slot reserves cleanly.
    guard.reserve_call(work, "judgment-0001-r1-a1", harness, timeout,
                       {"atomic_scope": ("H91.a.trig_ok", "case-1"),
                        "scenario_ids": ["trig_ok"]})
    assert guard.state["call_ledger"] == [{"parent": key,
                                           "name": "judgment-0001-r1-a1"}]
    # NotTriggered is a ValueError subclass (the driver's per-attempt
    # exception family) but NOT the latching Stopped.
    assert issubclass(T.NotTriggered, ValueError)
    assert not issubclass(T.NotTriggered, T.Stopped)


def test_mark_capture_runs_trigger_gate_after_channel_gate(tmp_path):
    """The full capture-completion path: channel gate first, then the
    trigger gate marks without stopping. A channel gate refusal is a
    PER-PARENT capture-family skip (component 6 self-heal - the upgraded
    semantics: an evaluation-point failure never latches the batch); the
    latching stop survives for the burn/mixing-protection classes, proven
    here by the first-failure latch on a synthetic stop."""
    profile = make_trigger_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    set_stage(guard, key, stage="capture", review_done=True)
    work = guard.work_dir(key)
    # Channel gate refusal skips the parent only: nothing latches, the
    # failure is recorded in the capture ledger, the envelope never sends.
    write_trigger_runtime(work, [{"id": "trig_ok",
                                  "actions": [], "events": []}])
    guard.mark_capture(work, None)
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    assert guard.state["first_failure"] is None
    assert guard.state["parents"][key]["failed"].startswith("channel_gate:")
    assert guard.state["parents"][key]["not_triggered"] == []
    assert [row["parent"] for row in guard.state["capture_failures"]] == [key]
    with pytest.raises(T.ParentSkipped, match="capture failure"):
        guard.reserve_call(work, "judgment-0001-r1-a1",
                           profile["policy"]["harness"],
                           profile["policy"]["timeout_seconds"],
                           {"atomic_scope": ("H91.a.trig_ok", "case-1"),
                            "scenario_ids": ["trig_ok"]})
    # The latching stop itself is intact for the preserved classes: a
    # synthetic first failure refuses every later call batch-wide.
    guard3 = make_guard(profile, tmp_path, "g3")
    guard3.stop("synthetic hard-stop class")
    set_stage(guard3, key, stage="capture", review_done=True)
    with pytest.raises(T.Stopped, match="Run already stopped"):
        guard3.reserve_call(guard3.work_dir(key), "acquire-0001",
                            profile["policy"]["harness"], 60, {})
    # A channel-clean capture runs the trigger gate beside it.
    guard2 = make_guard(profile, tmp_path, "g2")
    set_stage(guard2, key, stage="capture", review_done=True)
    write_trigger_runtime(work, [TRIG_SCENARIOS[name]["row"]()
                                 for name in TRIG_SCENARIOS])
    guard2.mark_capture(work, None)
    assert guard2.state["parents"][key]["channel_gate"] is True
    assert guard2.state["parents"][key]["not_triggered"] == [
        "adaptive_dead", "trig_dead", "trig_partial"]
    assert guard2.state["status"] == "RESERVED_NO_REFUND"


class _FakeResponse:
    def __init__(self, invocation_path):
        self.invocation_path = invocation_path


class _FakeFull:
    """Minimal stand-in for the frozen full module: every completed slot's
    call retains one distinct valid invocation."""
    def __init__(self, work_root):
        self.work_root = work_root
        self.calls = []

    def retained_judgment(self, work, name, *, allow_partial=False):
        path = Path(work) / "invocations" / f"{name}.txt"
        if name in self.calls:
            return None, None  # a repeated identity must fail the uniqueness set
        self.calls.append(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
        return _FakeResponse(str(path)), {"valid": True}


def _complete_slot(bindings, stem, verdict="PASS", **extra):
    slot = {"atom_id": bindings[stem]["atom_id"], "case_id": bindings[stem]["case_id"],
            "scenario_id": bindings[stem]["scenario_id"], "repeat": bindings[stem]["repeat"],
            "verdict": verdict, "judgment_completed": True, "accepted_attempt": 1,
            "first_attempt": {"valid": True, "verdict": verdict},
            "judgment": f"judgment-{stem}-a1-parsed.json",
            "process": f"judgment-{stem}-a1-process.json"}
    slot.update(extra)
    return slot


def test_verify_judgments_and_run_checks_with_gated_slots(tmp_path):
    """The three-layer equivalence with the conservative third state: gated
    slots appear as the recorded UNKNOWN-with-reason files, the ledger equals
    the whitelist minus gated, and the post-run status/ledger checks accept
    exactly planned-minus-gated completions."""
    profile = make_trigger_profile(tmp_path)
    parent = profile["parents"][0]
    bindings = parent["_slot_bindings"]
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    work = guard.work_dir(key)
    write_trigger_runtime(work, [TRIG_SCENARIOS[name]["row"]()
                                 for name in TRIG_SCENARIOS])
    guard.apply_trigger_gate(key)
    gated = set(guard.state["parents"][key]["not_triggered_slots"])
    sendable = [stem for stem in parent["_slots"] if stem not in gated]
    slots_dir = work / "slots"
    for stem in sendable:
        (slots_dir / f"{stem}.json").write_text(
            json.dumps(_complete_slot(bindings, stem)))
    for name in [f"judgment-{stem}-a1" for stem in sendable]:
        guard.state["parents"][key]["judgment_slots"].append(name)
        guard.state["call_ledger"].append({"parent": key, "name": name})
    guard.verify_judgments(work, _FakeFull(work))
    assert guard.state["parents"][key]["judgments_verified"] == len(parent["_slots"])

    # Post-run status: NEEDS_RETRY with completed == planned - gated passes;
    # the old COMPLETED expectation now fails (missing == gated is real).
    status_dir = work
    (status_dir / "validation-status.json").write_text(json.dumps(
        {"status": "NEEDS_RETRY", "parent_id": "H91",
         "planned_slots": len(parent["_slots"]),
         "completed_slots": len(parent["_slots"]) - len(gated)}))
    guard.verify_run_completion(key, work)
    (status_dir / "validation-status.json").write_text(json.dumps(
        {"status": "COMPLETED", "parent_id": "H91",
         "planned_slots": len(parent["_slots"]),
         "completed_slots": len(parent["_slots"])}))
    with pytest.raises(T.Stopped, match="incomplete one-shot run"):
        guard.verify_run_completion(key, work)
    # A gated slot that lost its marker (hand-edit class) is refused.
    tampered = next(iter(gated))
    slot = json.loads((slots_dir / f"{tampered}.json").read_text())
    slot.pop("preflight_error")
    (slots_dir / f"{tampered}.json").write_text(json.dumps(slot))
    with pytest.raises(T.Stopped, match="not the recorded not_triggered"):
        guard.verify_judgments(work, _FakeFull(work))
    # A gated slot that WAS dispatched fails the ledger equivalence.
    (slots_dir / f"{tampered}.json").write_text(json.dumps(
        {"verdict": "UNKNOWN", "judgment_completed": False,
         "preflight_error": "not_triggered: missing trigger traces: observe_projection"}))
    guard.state["parents"][key]["judgment_slots"].append(f"judgment-{tampered}-a1")
    with pytest.raises(T.Stopped, match="ledger judgment slots"):
        guard.verify_judgments(work, _FakeFull(work))
    guard.state["parents"][key]["judgment_slots"].pop()
    guard.verify_judgments(work, _FakeFull(work))
    # The effective-whitelist ledger check (launch()'s post-run rule): the
    # authorized review count must be present, the dispatched judgments equal
    # the whitelist minus gated, and a gated-slot send fails the equality.
    guard.state["call_ledger"].insert(0, {"parent": key, "name": "review-1"})
    guard.verify_run_ledger(key)
    guard.state["call_ledger"].append({"parent": key, "name": "judgment-0002-r1-a1"})
    with pytest.raises(T.Stopped, match="must equal the send whitelist exactly"):
        guard.verify_run_ledger(key)


# ================================ component 10: grouped + re-judge prep branch

def make_grouped_profile(tmp_path, *, grouping="grouped", budget=None, pinned=None):
    profile = make_trigger_profile(tmp_path, grouping=grouping)
    document = json.loads(json.dumps(
        {k: v for k, v in profile.items() if not k.startswith("_")}))
    document["extension_id"] = f"grouped-prep-{grouping}"
    document["output_name"] = f"output-grouped-prep-{grouping}"
    if budget is not None:
        document["budget"] = budget
    if pinned is not None:
        document["guard"] = {"judgment_send_whitelist": pinned}
    return T.load_profile(write_profile(tmp_path, document))


def test_grouped_profile_derivation_envelope_and_budget(tmp_path):
    """Grouped derivation: the per-slot whitelist stays the a1 envelope bound
    (worst case every case its own group), the re-judge allowance is one
    scheduled single per fresh slot, exact-whitelist pinning is refused, and
    the budget must pin the re-judge bucket; the acceptance carries the
    grouped limits."""
    profile = make_grouped_profile(tmp_path)
    parent = profile["parents"][0]
    assert profile["_totals"]["judgment_sends"] == len(parent["_whitelist"]) == 12
    assert parent["_rejudge_allowance"] == 12
    assert profile["_totals"]["rejudge_sends"] == 12
    assert profile["_totals"]["slots"] == 12
    # A pinned exact whitelist cannot express driver-derived group ids.
    with pytest.raises(T.Stopped, match="grouped mode cannot pin"):
        make_grouped_profile(tmp_path / "p", pinned=["judgment-0001-r1-a1"])
    # Budget pins must equal the derivation (re-judge included in the total).
    good = {"fresh_review_calls": 1, "judgment_calls": 12,
            "adaptive_decision_ceiling": 8, "slot_files": 12,
            "rejudge_calls": 12, "total_model_call_hard_ceiling": 33}
    make_grouped_profile(tmp_path / "b", budget=good)
    bad = dict(good, rejudge_calls=3)
    with pytest.raises(T.Stopped, match="budget does not equal the derivation"):
        make_grouped_profile(tmp_path / "b2", budget=bad)
    # Acceptance limits carry the grouped fields (single mode does not).
    profile = make_grouped_profile(tmp_path / "a")
    profile["_pins"] = T.fill_pins(T.profile_pins(profile))
    limits = T.expected_acceptance(profile)["limits"]
    assert limits["judgment_grouping"] == "grouped"
    assert limits["rejudge_call_allowance"] == 12
    assert limits["total_model_call_hard_ceiling"] == 33
    single = make_grouped_profile(tmp_path / "s", grouping="single")
    single["_pins"] = T.fill_pins(T.profile_pins(single))
    single_limits = T.expected_acceptance(single)["limits"]
    assert "judgment_grouping" not in single_limits
    assert single_limits["total_model_call_hard_ceiling"] == 21
    assert T.expected_acceptance(profile)["judgment_send_whitelist"][
        "T900/H91"]["group_send_form"].startswith("judgment-<group>-rN-a1")
    assert T.expected_acceptance(single)["judgment_send_whitelist"][
        "T900/H91"] == single["parents"][0]["_whitelist"]


def test_grouped_manifest_policy_binds_the_driver_vocabulary(tmp_path):
    """The frozen driver spells a grouped run judgment_grouping=scene; the
    launcher's experimental profile value is "grouped". The manifest-policy
    equality (validate_material's comparison, replayed verbatim semantics)
    maps between the two vocabularies and refuses every other spelling; the
    REAL v94 single manifest binds the example single profile as before."""
    def policy_equal(manifest_policy, profile_policy):
        return (manifest_policy.get("judgment_grouping")
                == T.DRIVER_GROUPING[profile_policy["judgment_grouping"]]
                and {k: v for k, v in manifest_policy.items()
                     if k != "judgment_grouping"}
                == {k: v for k, v in profile_policy.items()
                    if k != "judgment_grouping"})

    grouped = make_grouped_profile(tmp_path)["policy"]
    scene_manifest = dict(grouped, judgment_grouping="scene")
    grouped_manifest = dict(grouped, judgment_grouping="grouped")
    assert policy_equal(scene_manifest, grouped) is True
    assert policy_equal(grouped_manifest, grouped) is False
    assert policy_equal(dict(grouped, judgment_grouping="single"), grouped) is False
    single = make_grouped_profile(tmp_path / "s2", grouping="single")["policy"]
    assert policy_equal(dict(single, judgment_grouping="single"), single) is True
    missing_key = {k: v for k, v in single.items() if k != "judgment_grouping"}
    assert policy_equal(missing_key, single) is False  # a missing key never binds
    # Real-material anchor: the frozen v94 manifest is single and binds the
    # example profile exactly as before this branch existed.
    v94_manifest = json.loads(
        (V94_PREP / "manifest-minimax-t092-c10-1-v94.json").read_text())
    assert policy_equal(v94_manifest["policy"],
                        load_example_profile()["policy"]) is True


def test_grouped_reserve_call_envelope(tmp_path):
    """The grouped guard envelope: judgment-prepare is a zero-call local
    probe (no ledger entry), group sends validate the one-scenario frozen
    case-set scope, duplicates are refused, fresh single a1 names are outside
    the envelope, and only SCHEDULED a2 re-judge singles dispatch. Every
    latching refusal gets a fresh guard (a stopped guard refuses everything)."""
    profile = make_grouped_profile(tmp_path)
    key = "T900/H91"
    counter = [0]

    def fresh():
        counter[0] += 1
        guard = make_guard(profile, tmp_path, f"g{counter[0]}")
        set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
        return guard

    work = fresh().work_dir(key)
    harness = profile["policy"]["harness"]
    timeout = profile["policy"]["timeout_seconds"]
    bindings = {tuple(b) for b in profile["parents"][0]["_scenario_bindings"]["trig_ok"]}
    scope = [("trig_ok", atom, case) for atom, case in bindings]
    kwargs = {"scenario_ids": ["trig_ok"], "check_scope": scope}
    # The local sizing probe reserves nothing and latches nothing.
    guard = fresh()
    guard.reserve_call(work, "judgment-prepare", harness, timeout, kwargs)
    assert guard.state["call_ledger"] == []
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    # A group send reserves cleanly and cannot repeat (duplicate identity).
    guard = fresh()
    guard.reserve_call(work, "judgment-g0001-r1-a1", harness, timeout, kwargs)
    assert guard.state["call_ledger"] == [{"parent": key,
                                          "name": "judgment-g0001-r1-a1"}]
    with pytest.raises(T.Stopped, match="duplicate judgment slot identity"):
        guard.reserve_call(work, "judgment-g0001-r1-a1", harness, timeout, kwargs)
    # The scope must be one scenario's frozen case set.
    with pytest.raises(T.Stopped, match="frozen case set"):
        fresh().reserve_call(work, "judgment-g0002-r1-a1", harness, timeout,
                             {"scenario_ids": ["trig_ok"],
                              "check_scope": [("trig_ok", "H91.a.trig_ok", "case-1"),
                                              ("trig_dead", "H91.a.trig_dead", "case-1")]})
    with pytest.raises(T.Stopped, match="frozen case set"):
        fresh().reserve_call(work, "judgment-g0003-r1-a1", harness, timeout,
                             {"scenario_ids": ["trig_ok"],
                              "check_scope": [("trig_ok", "H91.a.trig_ok", "case-9")]})
    # Fresh single-name sends are outside the grouped envelope.
    with pytest.raises(T.Stopped, match="outside the grouped re-judge envelope"):
        fresh().reserve_call(work, "judgment-0001-r1-a1", harness, timeout,
                             {"atomic_scope": ("H91.a.trig_ok", "case-1"),
                              "scenario_ids": ["trig_ok"]})
    # A scheduled re-judge a2 single is the one authorized single form.
    guard = fresh()
    guard.state["parents"][key]["rejudge_slots"] = {"0001-r1": {
        "send": "judgment-0001-r1-a2", "reason": "unknown_verdict"}}
    guard.reserve_call(work, "judgment-0001-r1-a2", harness, timeout,
                       {"atomic_scope": ("H91.a.trig_ok", "case-1"),
                        "scenario_ids": ["trig_ok"]})
    # An a2 re-judge outside the schedule is refused.
    with pytest.raises(T.Stopped, match="outside the grouped re-judge envelope"):
        fresh().reserve_call(work, "judgment-0002-r1-a2", harness, timeout,
                             {"atomic_scope": ("H91.a.trig_dead", "case-1"),
                              "scenario_ids": ["trig_dead"]})


def test_grouped_send_needs_grouped_policy_and_prepare_needs_judgment_stage(tmp_path):
    """A single-mode profile refuses group calls and the prepare probe (the
    default keeps the exact baseline surface)."""
    profile = make_grouped_profile(tmp_path, grouping="single")
    key = "T900/H91"

    def fresh(name):
        guard = make_guard(profile, tmp_path, name)
        set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
        return guard

    work = fresh("s1").work_dir(key)
    harness = profile["policy"]["harness"]
    timeout = profile["policy"]["timeout_seconds"]
    with pytest.raises(T.Stopped, match="grouped judgment dispatch requires"):
        fresh("s2").reserve_call(work, "judgment-g0001-r1-a1", harness, timeout,
                                 {"scenario_ids": ["trig_ok"], "check_scope": []})
    with pytest.raises(T.Stopped, match="grouped-judgment local probe"):
        fresh("s3").reserve_call(work, "judgment-prepare", harness, timeout,
                                 {"scenario_ids": ["trig_ok"]})
    # And outside the judgment stage even a grouped profile refuses prepare.
    grouped = make_grouped_profile(tmp_path / "gr")
    guard = make_guard(grouped, tmp_path / "gr", "s4")
    set_stage(guard, key, stage="capture", review_done=True, capture_done=False)
    with pytest.raises(T.Stopped, match="grouped-judgment local probe"):
        guard.reserve_call(guard.work_dir(key), "judgment-prepare", harness, timeout,
                           {"scenario_ids": ["trig_ok"]})
    assert guard.state["call_ledger"] == []


def test_grouped_trigger_gate_interaction(tmp_path):
    """The trigger pre-check runs before any grouped send: a group covering a
    not-triggered scenario is refused non-latching, and the driver's own
    group formation would have excluded the pre-written preflight slots."""
    profile = make_grouped_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    work = guard.work_dir(key)
    write_trigger_runtime(work, [TRIG_SCENARIOS[name]["row"]()
                                 for name in TRIG_SCENARIOS])
    guard.apply_trigger_gate(key)
    harness = profile["policy"]["harness"]
    timeout = profile["policy"]["timeout_seconds"]
    bindings = {tuple(b)
                for b in profile["parents"][0]["_scenario_bindings"]["trig_dead"]}
    with pytest.raises(T.NotTriggered, match="never merge into grouped calls"):
        guard.reserve_call(work, "judgment-g0002-r1-a1", harness, timeout,
                           {"scenario_ids": ["trig_dead"],
                            "check_scope": [("trig_dead", atom, case)
                                            for atom, case in bindings]})
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    assert guard.state["first_failure"] is None
    assert guard.state["call_ledger"] == []
    # The gated slots exist as preflight-marked skips: the frozen driver's
    # call_group treats them as terminal and never selects them into a group.
    assert (work / "slots" / "0002-r1.json").is_file()


def test_plan_rejudge_slots_derivation(tmp_path):
    """The re-judge schedule: every UNKNOWN verdict and every member of a
    group containing a FAIL gets one single re-judge send; PASS in a clean
    group, incomplete slots and preflight drops are never re-judged."""
    records = [
        # clean PASS pair (two distinct groups, no FAIL): not scheduled
        {"_stem": "0001-r1", "verdict": "PASS", "judgment_completed": True,
         "batch_attempt": "judgment-batches/g0001-r1-a1.json"},
        {"_stem": "0001-r2", "verdict": "PASS", "judgment_completed": True,
         "batch_attempt": "judgment-batches/g0002-r1-a1.json"},
        # FAIL group: every member scheduled (the PASS sibling too)
        {"_stem": "0002-r1", "verdict": "FAIL", "judgment_completed": True,
         "batch_attempt": "judgment-batches/g0003-r1-a1.json"},
        {"_stem": "0003-r1", "verdict": "PASS", "judgment_completed": True,
         "batch_attempt": "judgment-batches/g0003-r1-a1.json"},
        # UNKNOWN verdict in a clean group: scheduled on its own
        {"_stem": "0002-r2", "verdict": "UNKNOWN", "judgment_completed": True,
         "batch_attempt": "judgment-batches/g0004-r1-a1.json"},
        # incomplete / dropped / gated: never scheduled
        {"_stem": "0003-r2", "verdict": "UNKNOWN", "judgment_completed": False},
        {"_stem": "0004-r1", "verdict": "UNKNOWN", "judgment_completed": False,
         "preflight_error": "Complete scene evidence exceeds grouped-call capacity"},
        {"_stem": "0004-r2", "verdict": "UNKNOWN", "judgment_completed": False,
         "preflight_error": "not_triggered: missing trigger traces"},
    ]
    plan = T.plan_rejudge_slots(records)
    assert sorted(plan) == ["0002-r1", "0002-r2", "0003-r1"]
    assert plan["0002-r1"] == {"send": "judgment-0002-r1-a2",
                               "reason": "group_contains_fail"}
    assert plan["0003-r1"]["reason"] == "group_contains_fail"
    assert plan["0002-r2"]["reason"] == "unknown_verdict"


def test_schedule_rejudge_writes_plan_and_state(tmp_path):
    """The guard's grouped post-pass: the schedule lands in launch-state and
    rejudge-plan.json with its budget, and the scheduled a2 sends reserve."""
    profile = make_grouped_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    work = guard.work_dir(key)
    bindings = profile["parents"][0]["_slot_bindings"]
    slots_dir = work / "slots"
    slots_dir.mkdir(parents=True)
    # One case judged FAIL in group g0001-r1; its sibling PASS in the same
    # group; the rest PASS in a clean group; all completed.
    for stem in profile["parents"][0]["_slots"]:
        group = ("judgment-batches/g0001-r1-a1.json"
                 if stem in ("0002-r1", "0003-r1")
                 else "judgment-batches/g0009-r1-a1.json"
                 if stem.endswith("r1") else "judgment-batches/g0009-r2-a1.json")
        verdict = "FAIL" if stem == "0002-r1" else "PASS"
        (slots_dir / f"{stem}.json").write_text(json.dumps(_complete_slot(
            bindings, stem, verdict=verdict, batch_attempt=group)))
    plan = guard.schedule_rejudge(key, work)
    assert sorted(plan) == ["0002-r1", "0003-r1"]
    assert guard.state["parents"][key]["rejudge_slots"] == plan
    document = json.loads((work / "rejudge-plan.json").read_text())
    assert document["schema"] == "hardbench37-launcher-rejudge-plan/v1"
    assert document["budget"] == {"rejudge_calls": 2, "allowance": 12}
    # The scheduled sends reserve under the grouped envelope.
    harness = profile["policy"]["harness"]
    timeout = profile["policy"]["timeout_seconds"]
    guard.reserve_call(work, "judgment-0002-r1-a2", harness, timeout,
                       {"atomic_scope": (bindings["0002-r1"]["atom_id"], "case-1"),
                        "scenario_ids": [bindings["0002-r1"]["scenario_id"]]})


def test_grouped_verify_judgments_over_retained_grouping(tmp_path):
    """The grouped three-layer equivalence: the retained judgment-groups.json
    must partition the planned slots into one-scenario/one-repeat groups, the
    dispatched group calls must cover exactly the sendable slots (planned
    minus imported, not_triggered and driver drops), every member slot's
    accepted alias must bind its group call, and dual-judgment independence
    holds per case (two votes, two calls)."""
    profile = make_grouped_profile(tmp_path)
    parent = profile["parents"][0]
    bindings = parent["_slot_bindings"]
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    work = guard.work_dir(key)
    write_trigger_runtime(work, [TRIG_SCENARIOS[name]["row"]()
                                 for name in TRIG_SCENARIOS])
    guard.apply_trigger_gate(key)
    gated = set(guard.state["parents"][key]["not_triggered_slots"])
    sendable = [stem for stem in parent["_slots"] if stem not in gated]
    # One group per (scenario, repeat) - the one-case-per-scenario shape.
    groups, group_of = [], {}
    order = ["trig_ok", "trig_dead", "trig_partial", "adaptive_ok",
             "adaptive_dead", "src_only"]
    for repeat in (1, 2):
        for index, scenario in enumerate(order, start=1 + (repeat - 1) * 6):
            group_id = f"g{index:04d}-r{repeat}"
            stem = f"{order.index(scenario) + 1:04d}-r{repeat}"
            groups.append({"id": group_id, "slots": [f"{stem}.json"]})
            group_of[stem] = group_id
    (work / "judgment-groups.json").write_text(json.dumps({
        "schema": "atomic-judge-groups/v1", "inputs": {}, "max_cases": 4,
        "max_prompt_chars": 950000, "groups": groups}))
    slots_dir = work / "slots"
    slots_dir.mkdir(parents=True, exist_ok=True)
    for stem in sendable:
        group_id = group_of[stem]
        verdict = "UNKNOWN" if stem == "0001-r1" else "PASS"
        (slots_dir / f"{stem}.json").write_text(json.dumps(_complete_slot(
            bindings, stem, verdict=verdict,
            judgment=f"judgment-{group_id}-a1-parsed.json",
            process=f"judgment-{group_id}-a1-process.json",
            batch_attempt=f"judgment-batches/{group_id}-a1.json")))
    for stem in sendable:
        name = f"judgment-{group_of[stem]}-a1"
        guard.state["parents"][key]["judgment_slots"].append(name)
        guard.state["call_ledger"].append({"parent": key, "name": name})
    guard.verify_judgments(work, _FakeFull(work))
    assert guard.state["parents"][key]["judgment_groups"]["schema"] == (
        "atomic-judge-groups/v1")
    # The grouped re-judge schedule follows the verified parse (UNKNOWN slot).
    plan = guard.schedule_rejudge(key, work)
    assert plan == {"0001-r1": {"send": "judgment-0001-r1-a2",
                                "reason": "unknown_verdict"}}
    # Post-run checks: NEEDS_RETRY with completed == planned - gated, and the
    # grouped envelope accepts the dispatched group calls.
    (work / "validation-status.json").write_text(json.dumps(
        {"status": "NEEDS_RETRY", "parent_id": "H91",
         "planned_slots": 12, "completed_slots": 12 - len(gated)}))
    guard.verify_run_completion(key, work)
    guard.state["call_ledger"].insert(0, {"parent": key, "name": "review-1"})
    guard.verify_run_ledger(key)
    # Negatives: a group spanning two scenarios is refused ...
    bad_groups = json.loads((work / "judgment-groups.json").read_text())
    bad_groups["groups"][0]["slots"].append("0002-r1.json")
    (work / "judgment-groups.json").write_text(json.dumps(bad_groups))
    with pytest.raises(T.Stopped, match="spans several scenarios/repeats"):
        guard2 = make_guard(profile, tmp_path, "neg1")
        set_stage(guard2, key, stage="judgment", capture_done=True, channel_gate=True)
        guard2.state["parents"][key]["not_triggered_slots"] = sorted(gated)
        guard2.verify_judgments(work, _FakeFull(work))
    # ... a member alias bound to the wrong repeat is refused ...
    (work / "judgment-groups.json").write_text(json.dumps({
        "schema": "atomic-judge-groups/v1", "inputs": {}, "max_cases": 4,
        "max_prompt_chars": 950000, "groups": groups}))
    slot = json.loads((slots_dir / "0004-r1.json").read_text())
    slot["judgment"] = "judgment-g0010-r2-a1-parsed.json"
    (slots_dir / "0004-r1.json").write_text(json.dumps(slot))
    guard3 = make_guard(profile, tmp_path, "neg3")
    set_stage(guard3, key, stage="judgment", capture_done=True, channel_gate=True)
    guard3.state["parents"][key]["not_triggered_slots"] = sorted(gated)
    guard3.state["parents"][key]["judgment_slots"].extend(
        f"judgment-{group_of[stem]}-a1" for stem in sendable)
    with pytest.raises(T.Stopped, match="one-shot a1 grouped judgment"):
        guard3.verify_judgments(work, _FakeFull(work))
    # ... and a dispatched group outside the retained grouping is refused.
    slot = json.loads((slots_dir / "0004-r1.json").read_text())
    slot["judgment"] = "judgment-g0004-r1-a1-parsed.json"
    (slots_dir / "0004-r1.json").write_text(json.dumps(slot))
    with pytest.raises(T.Stopped, match="outside the retained grouping"):
        guard4 = make_guard(profile, tmp_path, "neg4")
        set_stage(guard4, key, stage="judgment", capture_done=True, channel_gate=True)
        guard4.state["parents"][key]["not_triggered_slots"] = sorted(gated)
        guard4.state["parents"][key]["judgment_slots"].append("judgment-g0099-r1-a1")
        guard4.verify_judgments(work, _FakeFull(work))


def test_default_single_mode_is_byte_for_byte_baseline(tmp_path):
    """The default keeps the exact baseline surface: single profiles derive
    zero re-judge allowance, refuse every grouped name form, keep the
    manifest binding at "single", and the re-judge plan stays empty."""
    single = make_grouped_profile(tmp_path, grouping="single")
    parent = single["parents"][0]
    assert parent["_rejudge_allowance"] == 0
    assert single["_totals"]["rejudge_sends"] == 0
    assert single["_totals"]["slots"] == len(parent["_slots"])
    # The example profile (a real v103-106-shaped single profile) loads with
    # identical derived values as before this branch.
    example = load_example_profile()
    assert example["parents"][0]["_rejudge_allowance"] == 0
    assert example["_totals"]["rejudge_sends"] == 0
    assert example["_totals"]["judgment_sends"] == 22
    # A single manifest cannot be dispatched grouped and vice versa.
    assert T.DRIVER_GROUPING == {"single": "single", "grouped": "scene"}
    # The single guard still refuses group calls and the prepare probe
    # (covered above) and re-judge scheduling produces an empty plan for a
    # single-shaped slot layout (batch_attempt never appears in single runs).
    records = [{"_stem": "0001-r1", "verdict": "PASS", "judgment_completed": True,
                "judgment": "judgment-0001-r1-a1-parsed.json"}]
    assert T.plan_rejudge_slots(records) == {}


# ======================== per-parent review skip (component 6 amendment)
#
# The r12-interaction economics fix: 4 of 8 p6 waves (v103/v108/v109/v111)
# died to a FIRST-parent independent-review rejection - the old guard's
# mark_review latched the whole batch, so every later parent's first
# reserve_call raised Stopped and the driver paused the pool (v111: 15
# parents, the first one rejected on a real material defect, 14 innocent
# parents dead beside it; the historical pool's true defect rate is
# 20-40%, so one rejection is evidence about ONE parent). A rejected
# parent leaves ZERO downstream calls - no burn risk - so the skip is
# per-parent and non-latching; capture/judgment-stage transmission,
# budget and gate failures keep the latching stop.

REJECTED_PARENT_STATUS = {
    # The REAL v111 shape of a review-rejected parent's driver record
    # (output-p6wave1-v111/T011/C6#4/validation-status.json): status=ERROR,
    # CandidateFailure wrapping "Independent acquisition review rejected",
    # and NO planned_slots/completed_slots judgment accounting.
    "status": "ERROR", "parent_id": "H91",
    "error_type": "CandidateFailure",
    "error": "invalid_scene_attempt: review: invalid_scene_attempt: "
             "Independent acquisition review rejected: [\"...the observation "
             "window is bound to the wrong point-phase snapshot...\"]",
}


def make_review_skip_profile(tmp_path, parents=("H91", "H92")):
    """A synthetic fresh-mode MULTI-parent profile over the trigger-gate
    scenario set: every parent gets its own registry row against the one
    frozen plan, so guard-level batch economics (one parent rejected, the
    rest running) are exercisable offline."""
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    make_trigger_profile(tmp_path)  # writes plan.json (6 scenarios) for T900
    policy = json.loads((tmp_path / "m.json").read_text())["policy"]
    (tmp_path / "m.json").write_text(json.dumps(
        {"schema": "trig", "tasks": [{"id": "T900", "parent_ids": list(parents)}],
         "policy": policy}) + "\n")
    (tmp_path / "r.json").write_text(json.dumps(
        {"schema": "trig", "candidates": [
            {"task_id": "T900", "parent_id": parent,
             "plan_path": str(tmp_path / "plan.json")}
            for parent in parents]}) + "\n")
    channels = {"trig_ok": ["state"], "trig_dead": [], "trig_partial": [],
                "adaptive_ok": ["state"], "adaptive_dead": ["state"],
                "src_only": []}
    document = {
        "schema": T.PROFILE_SCHEMA, "extension_id": "review-skip",
        "output_name": "output-review-skip", "policy": policy,
        "identity": {"policy_mode": "fresh",
                     "manifest": str(tmp_path / "m.json"),
                     "registry": str(tmp_path / "r.json")},
        "parents": [{"task": "T900", "parent": parent,
                     "scenarios_channels": channels,
                     "imported_slots": [], "fresh_review_calls": 1}
                    for parent in parents],
        "concurrency": {"policy": policy["concurrency"], "effective_send_gate": 2},
    }
    return T.load_profile(write_profile(tmp_path, document))


def test_review_rejection_skips_parent_batch_completes_partial(tmp_path):
    """(a) The two-parent economics: the FIRST parent's review is rejected -
    it is skipped per-parent (recorded in review_rejections, nothing
    latched) - and the SECOND parent runs review -> capture -> gated
    judgment to completion; both post-run checks pass and the terminal
    state is PARTIAL_COMPLETED_REVIEW_REJECTIONS."""
    profile = make_review_skip_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key1, key2 = "T900/H91", "T900/H92"
    work1, work2 = guard.work_dir(key1), guard.work_dir(key2)
    harness, timeout = (profile["policy"]["harness"],
                        profile["policy"]["timeout_seconds"])
    # Parent 1: the review call dispatches and is REJECTED.
    work1.mkdir(parents=True, exist_ok=True)
    guard.reserve_call(work1, "review-1", harness, timeout, {})
    guard.mark_review(work1, False)
    state1 = guard.state["parents"][key1]
    assert state1["failed"] == "review_rejected"
    assert state1["stage"] == "failed"
    assert guard.state["review_rejections"] == [
        {"parent": key1, "name": "review-1", "failure": "review_rejected"}]
    # The old first-failure batch kill is gone: nothing latched.
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    assert guard.state["first_failure"] is None
    # Parent 2 runs the whole pipeline while parent 1 is dead.
    guard.reserve_call(work2, "review-1", harness, timeout, {})
    guard.mark_review(work2, True)
    write_trigger_runtime(work2, [TRIG_SCENARIOS[name]["row"]()
                                  for name in TRIG_SCENARIOS])
    guard.mark_capture(work2, None)
    parent2 = next(p for p in profile["parents"]
                   if f"{p['task']}/{p['parent']}" == key2)
    bindings = parent2["_slot_bindings"]
    gated = set(guard.state["parents"][key2]["not_triggered_slots"])
    sendable = [stem for stem in parent2["_slots"] if stem not in gated]
    for stem in sendable:
        binding = bindings[stem]
        guard.reserve_call(work2, f"judgment-{stem}-a1", harness, timeout,
                           {"atomic_scope": (binding["atom_id"], binding["case_id"]),
                            "scenario_ids": [binding["scenario_id"]]})
        (work2 / "slots" / f"{stem}.json").write_text(
            json.dumps(_complete_slot(bindings, stem)))
    guard.verify_judgments(work2, _FakeFull(work2))
    assert guard.state["parents"][key2]["judgments_verified"] == len(parent2["_slots"])
    # Post-run: the rejected parent carries the driver's own failure record
    # (the real v111 shape); the healthy parent completes planned-minus-gated.
    (work1 / "validation-status.json").write_text(
        json.dumps(REJECTED_PARENT_STATUS))
    (work2 / "validation-status.json").write_text(json.dumps(
        {"status": "NEEDS_RETRY", "parent_id": "H92",
         "planned_slots": len(parent2["_slots"]),
         "completed_slots": len(parent2["_slots"]) - len(gated)}))
    guard.verify_run_completion(key1, work1)  # accepted as the recorded skip
    guard.verify_run_completion(key2, work2)
    guard.verify_run_ledger(key1)             # zero judgment dispatches
    guard.verify_run_ledger(key2)
    guard.finalize_terminal_status()
    assert guard.state["status"] == "PARTIAL_COMPLETED_WITH_FAILURES"
    assert guard.state["completion"] == {
        "planned_parents": 2,
        "parent_terminals": {key1: "REVIEW_REJECTED", key2: "COMPLETED"},
        "completed_parents": [key2],
        "failed_parents": {"REVIEW_REJECTED": [key1]}}
    assert guard.state["parents"][key1]["terminal"] == "REVIEW_REJECTED"
    assert guard.state["parents"][key2]["terminal"] == "COMPLETED"
    # No judgment work may hide under the skip: a rejected parent whose
    # driver record claims COMPLETED slots is refused.
    (work1 / "validation-status.json").write_text(json.dumps(
        {"status": "COMPLETED", "parent_id": "H91",
         "planned_slots": len(parent2["_slots"]),
         "completed_slots": len(parent2["_slots"])}))
    with pytest.raises(T.Stopped, match="zero judgment accounting"):
        guard.verify_run_completion(key1, work1)


def test_all_parents_review_rejected_partial_zero_judgments(tmp_path):
    """(b) Every parent rejected: the run still verifies (each parent's
    driver record corroborates its skip), ZERO judgment sends dispatch,
    and the terminal state is PARTIAL - not a latched stop."""
    profile = make_review_skip_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    harness, timeout = (profile["policy"]["harness"],
                        profile["policy"]["timeout_seconds"])
    for key in ("T900/H91", "T900/H92"):
        work = guard.work_dir(key)
        work.mkdir(parents=True, exist_ok=True)
        guard.reserve_call(work, "review-1", harness, timeout, {})
        guard.mark_review(work, False)
        (work / "validation-status.json").write_text(
            json.dumps(REJECTED_PARENT_STATUS))
        guard.verify_run_completion(key, work)
        guard.verify_run_ledger(key)
    # The ledger holds exactly the two authorized review calls: a rejection
    # spends its one review call and nothing else.
    assert [row["name"] for row in guard.state["call_ledger"]] == [
        "review-1", "review-1"]
    assert not any(row["name"].startswith("judgment-")
                   for row in guard.state["call_ledger"])
    assert guard.state["first_failure"] is None
    guard.finalize_terminal_status()
    assert guard.state["status"] == "PARTIAL_COMPLETED_WITH_FAILURES"
    assert guard.state["completion"] == {
        "planned_parents": 2,
        "parent_terminals": {"T900/H91": "REVIEW_REJECTED",
                             "T900/H92": "REVIEW_REJECTED"},
        "completed_parents": [],
        "failed_parents": {"REVIEW_REJECTED": ["T900/H91", "T900/H92"]}}


def test_review_approval_terminal_state_unchanged(tmp_path):
    """(c) Regression: an approved review behaves exactly as before - the
    parent advances to capture, review_rejections stays empty, and a
    zero-rejection zero-failure run still ends COMPLETED_NO_RELAUNCH."""
    profile = make_review_skip_profile(tmp_path, parents=("H91",))
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    work = guard.work_dir(key)
    guard.reserve_call(work, "review-1", profile["policy"]["harness"],
                       profile["policy"]["timeout_seconds"], {})
    guard.mark_review(work, True)
    state = guard.state["parents"][key]
    assert state["failed"] is None and state["stage"] == "capture"
    assert state["review_done"] is True
    assert guard.state["review_rejections"] == []
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    guard.finalize_terminal_status()
    assert guard.state["status"] == "COMPLETED_NO_RELAUNCH"
    assert guard.state["completion"] == {
        "planned_parents": 1,
        "parent_terminals": {key: "COMPLETED"},
        "completed_parents": [key],
        "failed_parents": {}}


def test_rejected_parent_slots_never_send_and_batch_continues(tmp_path):
    """(d) Whitelist deduction, live side: after a review rejection every
    further model call for that parent - judgment slot, acquire, anything -
    is refused NON-LATCHING (ParentSkipped, the NotTriggered
    contract), so a residual attempt can never take the remaining parents
    down with it; the next parent reserves cleanly and the post-run ledger
    check expects an empty dispatch set for the rejected parent."""
    profile = make_review_skip_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key1, key2 = "T900/H91", "T900/H92"
    work1, work2 = guard.work_dir(key1), guard.work_dir(key2)
    harness, timeout = (profile["policy"]["harness"],
                        profile["policy"]["timeout_seconds"])
    guard.reserve_call(work1, "review-1", harness, timeout, {})
    guard.mark_review(work1, False)
    kwargs = {"atomic_scope": ("H91.a.trig_ok", "case-1"),
              "scenario_ids": ["trig_ok"]}
    with pytest.raises(T.ParentSkipped, match="review failure"):
        guard.reserve_call(work1, "judgment-0001-r1-a1", harness, timeout, kwargs)
    with pytest.raises(T.ParentSkipped, match="review failure"):
        guard.reserve_call(work1, "acquire-0001", harness, 60, {"data": "x"})
    # Non-latching: no stop, no first failure, no phantom ledger entry.
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    assert guard.state["first_failure"] is None
    assert guard.state["call_ledger"] == [{"parent": key1, "name": "review-1"}]
    # The refusal follows the driver-recordable ValueError family (like
    # NotTriggered) and is not the latching Stopped.
    assert issubclass(T.ParentSkipped, ValueError)
    assert not issubclass(T.ParentSkipped, T.Stopped)
    # The batch continues: the next parent's review reserves cleanly.
    guard.reserve_call(work2, "review-1", harness, timeout, {})
    assert guard.state["call_ledger"][-1] == {"parent": key2, "name": "review-1"}
    # Post-run deduction: the rejected parent's expected dispatch set is
    # exactly empty (its whole envelope left the whitelist).
    guard.verify_run_ledger(key1)


def test_capture_and_channel_failures_skip_parents_batch_completes(tmp_path):
    """(e) The capture family (the v104/v105/v106 batch kills): a capture
    death (execute_plan raised) and an evidence-channel refusal each latch
    ONLY their parent - recorded in capture_failures, envelopes never send,
    driver records corroborate - and the healthy parent runs to completion;
    the run ends PARTIAL_COMPLETED_WITH_FAILURES with exact per-parent
    terminals."""
    profile = make_review_skip_profile(
        tmp_path, parents=("H91", "H92", "H93"))
    guard = make_guard(profile, tmp_path)
    keys = {name: f"T900/{name}" for name in ("H91", "H92", "H93")}
    harness, timeout = (profile["policy"]["harness"],
                        profile["policy"]["timeout_seconds"])
    # H91: capture death - execute_plan raised (plan/environment mismatch,
    # adaptive transmission death, capture InvalidAttempt class).
    work1 = guard.work_dir(keys["H91"])
    work1.mkdir(parents=True, exist_ok=True)
    guard.reserve_call(work1, "review-1", harness, timeout, {})
    guard.mark_review(work1, True)
    guard.mark_capture(work1, "InvalidAttempt")
    # H92: evidence-channel refusal - the local gate rejects the captured
    # evidence, the parent never reaches judgment.
    work2 = guard.work_dir(keys["H92"])
    write_trigger_runtime(work2, [{"id": "trig_ok", "actions": [], "events": []}])
    guard.reserve_call(work2, "review-1", harness, timeout, {})
    guard.mark_review(work2, True)
    guard.mark_capture(work2, None)
    for key, work in ((keys["H91"], work1), (keys["H92"], work2)):
        state = guard.state["parents"][key]
        assert state["stage"] == "failed" and state["failed"]
    assert guard.state["parents"][keys["H91"]]["failed"] == (
        "capture_failure:InvalidAttempt")
    assert guard.state["parents"][keys["H92"]]["failed"].startswith(
        "channel_gate:")
    assert {row["parent"] for row in guard.state["capture_failures"]} == {
        keys["H91"], keys["H92"]}
    # Nothing latched: the old v104/v105/v106 capture batch kill is gone.
    assert guard.state["status"] == "RESERVED_NO_REFUND"
    assert guard.state["first_failure"] is None
    # H93 runs the whole pipeline to completion.
    work3 = guard.work_dir(keys["H93"])
    guard.reserve_call(work3, "review-1", harness, timeout, {})
    guard.mark_review(work3, True)
    write_trigger_runtime(work3, [TRIG_SCENARIOS[name]["row"]()
                                  for name in TRIG_SCENARIOS])
    guard.mark_capture(work3, None)
    parent3 = next(p for p in profile["parents"]
                   if f"{p['task']}/{p['parent']}" == keys["H93"])
    bindings = parent3["_slot_bindings"]
    gated = set(guard.state["parents"][keys["H93"]]["not_triggered_slots"])
    sendable = [stem for stem in parent3["_slots"] if stem not in gated]
    for stem in sendable:
        binding = bindings[stem]
        guard.reserve_call(work3, f"judgment-{stem}-a1", harness, timeout,
                           {"atomic_scope": (binding["atom_id"], binding["case_id"]),
                            "scenario_ids": [binding["scenario_id"]]})
        (work3 / "slots" / f"{stem}.json").write_text(
            json.dumps(_complete_slot(bindings, stem)))
    guard.verify_judgments(work3, _FakeFull(work3))
    # Residual sends for a capture-dead parent are refused NON-LATCHING
    # (its whole judgment envelope left the whitelist).
    with pytest.raises(T.ParentSkipped, match="capture failure"):
        guard.reserve_call(work1, "judgment-0001-r1-a1", harness, timeout,
                           {"atomic_scope": ("a", "c"), "scenario_ids": ["trig_ok"]})
    assert guard.state["first_failure"] is None
    # Post-run: the two skipped parents carry the driver's per-parent
    # failure records; the healthy parent completes planned-minus-gated.
    for key, work in ((keys["H91"], work1), (keys["H92"], work2)):
        (work / "validation-status.json").write_text(json.dumps(
            {"status": "ERROR", "parent_id": key.split("/")[1],
             "error_type": "CandidateFailure",
             "error": "capture: ..."}))
        guard.verify_run_completion(key, work)
        guard.verify_run_ledger(key)  # zero judgment dispatches
    (work3 / "validation-status.json").write_text(json.dumps(
        {"status": "NEEDS_RETRY", "parent_id": "H93",
         "planned_slots": len(parent3["_slots"]),
         "completed_slots": len(parent3["_slots"]) - len(gated)}))
    guard.verify_run_completion(keys["H93"], work3)
    guard.verify_run_ledger(keys["H93"])
    guard.finalize_terminal_status()
    assert guard.state["status"] == "PARTIAL_COMPLETED_WITH_FAILURES"
    assert guard.state["completion"]["parent_terminals"] == {
        keys["H91"]: "CAPTURE_FAILED", keys["H92"]: "CAPTURE_FAILED",
        keys["H93"]: "COMPLETED"}
    assert guard.state["completion"]["failed_parents"] == {
        "CAPTURE_FAILED": [keys["H91"], keys["H92"]]}


def test_mixed_per_parent_failures_traceable_terminals(tmp_path):
    """(g) The coordinator's mixed batch: one review rejection + one capture
    death + the rest passing -> PARTIAL_COMPLETED_WITH_FAILURES with each
    family in its own ledger and an exact per-parent terminal map."""
    profile = make_review_skip_profile(tmp_path, parents=("H91", "H92", "H93"))
    guard = make_guard(profile, tmp_path)
    key1, key2, key3 = "T900/H91", "T900/H92", "T900/H93"
    harness, timeout = (profile["policy"]["harness"],
                        profile["policy"]["timeout_seconds"])
    # H91: review rejected.
    work1 = guard.work_dir(key1)
    work1.mkdir(parents=True, exist_ok=True)
    guard.reserve_call(work1, "review-1", harness, timeout, {})
    guard.mark_review(work1, False)
    # H92: capture death.
    work2 = guard.work_dir(key2)
    work2.mkdir(parents=True, exist_ok=True)
    guard.reserve_call(work2, "review-1", harness, timeout, {})
    guard.mark_review(work2, True)
    guard.mark_capture(work2, "RuntimeError")
    # H93: passes.
    work3 = guard.work_dir(key3)
    guard.reserve_call(work3, "review-1", harness, timeout, {})
    guard.mark_review(work3, True)
    write_trigger_runtime(work3, [TRIG_SCENARIOS[name]["row"]()
                                  for name in TRIG_SCENARIOS])
    guard.mark_capture(work3, None)
    parent3 = next(p for p in profile["parents"]
                   if f"{p['task']}/{p['parent']}" == key3)
    bindings = parent3["_slot_bindings"]
    gated = set(guard.state["parents"][key3]["not_triggered_slots"])
    for stem in parent3["_slots"]:
        if stem in gated:
            continue
        binding = bindings[stem]
        guard.reserve_call(work3, f"judgment-{stem}-a1", harness, timeout,
                           {"atomic_scope": (binding["atom_id"], binding["case_id"]),
                            "scenario_ids": [binding["scenario_id"]]})
        (work3 / "slots" / f"{stem}.json").write_text(
            json.dumps(_complete_slot(bindings, stem)))
    guard.verify_judgments(work3, _FakeFull(work3))
    (work1 / "validation-status.json").write_text(
        json.dumps(REJECTED_PARENT_STATUS))
    (work2 / "validation-status.json").write_text(json.dumps(
        {"status": "ERROR", "parent_id": "H92",
         "error_type": "CandidateFailure", "error": "capture: ..."}))
    (work3 / "validation-status.json").write_text(json.dumps(
        {"status": "NEEDS_RETRY", "parent_id": "H93",
         "planned_slots": len(parent3["_slots"]),
         "completed_slots": len(parent3["_slots"]) - len(gated)}))
    for key, work in ((key1, work1), (key2, work2), (key3, work3)):
        guard.verify_run_completion(key, work)
        guard.verify_run_ledger(key)
    guard.finalize_terminal_status()
    assert guard.state["status"] == "PARTIAL_COMPLETED_WITH_FAILURES"
    assert guard.state["completion"] == {
        "planned_parents": 3,
        "parent_terminals": {key1: "REVIEW_REJECTED", key2: "CAPTURE_FAILED",
                             key3: "COMPLETED"},
        "completed_parents": [key3],
        "failed_parents": {"REVIEW_REJECTED": [key1],
                           "CAPTURE_FAILED": [key2]}}
    # Each family keeps its own call_ledger-shaped audit trail.
    assert [row["parent"] for row in guard.state["review_rejections"]] == [key1]
    assert [row["parent"] for row in guard.state["capture_failures"]] == [key2]
    assert guard.state["judgment_failures"] == []


def _casualty_slot(bindings, stem, kind="service"):
    slot = _complete_slot(bindings, stem)
    slot.update(verdict="UNKNOWN", judgment_completed=False, accepted_attempt=None,
                first_attempt={"valid": False}, judgment=None, process=None,
                last_error_type="JudgeUnmeasurable", last_error_kind=kind,
                attempt_limit=1)
    return slot


def test_duplicate_parent_rejected_at_profile_load(tmp_path):
    profile = make_review_skip_profile(tmp_path, parents=("H91", "H92"))
    path = Path(profile["_path"])
    document = T.read(path)
    document["parents"].append(dict(document["parents"][0]))
    T.write(path, document)
    with pytest.raises(T.Stopped, match="Duplicate parent.*T900/H91"):
        T.load_profile(path)


@pytest.mark.parametrize("case", ["verified", "no_receipt", "tampered_wire", "wrong_scope", "auth"])
def test_current_driver_returns_three_votes_and_verified_503(tmp_path, monkeypatch, case):
    monkeypatch.syspath_prepend(str(HERE.parents[2] / "tests"))
    from scripts import run_artifact_validation as driver, run_full_task_evaluation as full
    from app.services import scene_harness as scene
    from test_full_task_evaluation import checkpoint
    from test_full_task_resume import http_failure, wire

    work, spec, frozen, _ = checkpoint(tmp_path)
    profile = make_review_skip_profile(tmp_path / "prep", parents=("H91",))
    policy = {
        **profile["policy"], **frozen["manifest"]["policy"],
        "base_url": "https://offline.invalid/v1", "reasoning_effort": "high",
        "api_protocol": "openai",
    }
    frozen["manifest"]["policy"] = policy
    doc = T.read(Path(profile["_path"]))
    doc["policy"] = policy
    doc["parents"][0]["scenarios_channels"] = {"shot": ["state"]}
    registry = T.read(T.root_path(doc["identity"]["registry"]))
    registry["candidates"][0]["plan_path"] = str(work / "plan.json")
    T.write(T.root_path(doc["identity"]["registry"]), registry)
    profile = T.load_profile(write_profile(tmp_path / "prep", doc))
    T.pin_parameter_env(profile)
    calls, _ = wire(monkeypatch, spec, {
        "judgment-0001-r1-a1": http_failure(401 if case == "auth" else 503),
        "judgment-0001-r2-a1": "UNKNOWN",
    })
    monkeypatch.setattr(driver, "invoke_json", full.invoke_json)
    judge = driver.judge_checkpoint

    async def with_receipt_fault(work, *args, **kwargs):
        slots = await judge(work, *args, **kwargs)
        alias = work / "judgment-0001-r1-a1-process.json"
        if case == "no_receipt":
            alias.unlink()
        elif case == "tampered_wire":
            (work / T.read(alias)["invocation"] / "response-wire.bin").write_bytes(b"changed")
        elif case == "wrong_scope":
            path = work / "slots/0001-r1.json"
            T.write(path, {**T.read(path), "case_id": "other"})
        return slots

    monkeypatch.setattr(driver, "judge_checkpoint", with_receipt_fault)
    logical_work = tmp_path / "out" / "T900" / "H91"
    logical_work.parent.mkdir(parents=True)
    work.rename(logical_work)
    guard = make_guard(profile, tmp_path)
    key = "T900/H91"
    guard.reserve_call(logical_work, "review-1", policy["harness"], policy["timeout_seconds"], {})
    guard.mark_review(logical_work, True)
    set_stage(guard, key, stage="judgment", capture_done=True, channel_gate=True)
    with T.guarded_runner(profile, (driver, full, scene), guard):
        if case != "verified":
            error = full.JudgeInfrastructureInterrupted if case == "auth" else T.Stopped
            with pytest.raises(error):
                asyncio.run(driver.judge_checkpoint(logical_work, frozen, asyncio.Semaphore(1)))
            assert guard.state["status"] == "STOPPED_NO_REFUND"
            assert not guard.state["judgment_failures"]
            assert len(calls) == (1 if case == "auth" else 4)
            return
        slots = asyncio.run(driver.judge_checkpoint(logical_work, frozen, asyncio.Semaphore(1)))
        assert not driver.needs_automatic_retry(logical_work, slots)
    assert calls == ["judgment-0001-r1-a1", "judgment-0001-r2-a1",
                     "judgment-0002-r1-a1", "judgment-0002-r2-a1"]
    assert [(slot["judgment_completed"], slot["verdict"]) for slot in slots] == [
        (False, "UNKNOWN"), (True, "UNKNOWN"), (True, "PASS"), (True, "PASS")]
    resume = T.read(logical_work / "resume-status.json")
    assert resume == {"status": "NEEDS_ATTENTION", "planned_slots": 4, "completed_slots": 3,
                      "unsent_slots": [], "interruption": None}
    T.write(logical_work / "validation-status.json",
            {"status": "NEEDS_RETRY", "planned_slots": 4, "completed_slots": 3})
    guard.verify_run_completion(key, logical_work)
    guard.verify_run_ledger(key)
    guard.finalize_terminal_status()
    assert guard.state["status"] == "PARTIAL_COMPLETED_WITH_FAILURES"
    assert guard.state["parents"][key]["terminal"] == "JUDGMENT_FAILED"
    assert guard.state["parents"][key]["judgment_casualty_slots"] == ["0001-r1"]
    assert T.read(logical_work / "judgment-0001-r1-a1-process.json")["http_status"] == 503


def test_judgment_infra_failure_partial_slots_continue_batch(tmp_path):
    """(f) The judgment family: judge_checkpoint raises on a local infra
    outage only AFTER recording per-slot casualties (dispatched once,
    UNKNOWN + infra kind) and the unsent queue (no slot file) in
    resume-status.json. The launcher owns the failure per-parent: the
    casualty/unsent shapes are the only incomplete slots accepted, the
    ledger equals whitelist minus gated minus unsent, and the healthy
    sibling still completes - PARTIAL with JUDGMENT_FAILED."""
    profile = make_review_skip_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key1, key2 = "T900/H91", "T900/H92"
    work1, work2 = guard.work_dir(key1), guard.work_dir(key2)
    harness, timeout = (profile["policy"]["harness"],
                        profile["policy"]["timeout_seconds"])
    # Parent 1: review + capture pass, then the judgment stage dies mid-run.
    guard.reserve_call(work1, "review-1", harness, timeout, {})
    guard.mark_review(work1, True)
    write_trigger_runtime(work1, [TRIG_SCENARIOS[name]["row"]()
                                  for name in TRIG_SCENARIOS])
    guard.mark_capture(work1, None)
    parent1 = next(p for p in profile["parents"]
                   if f"{p['task']}/{p['parent']}" == key1)
    bindings = parent1["_slot_bindings"]
    gated = set(guard.state["parents"][key1]["not_triggered_slots"])
    sendable = [stem for stem in parent1["_slots"] if stem not in gated]
    casualty_stem, unsent_stem = sendable[-1], sendable[-2]
    for stem in sendable:
        if stem in (casualty_stem, unsent_stem):
            continue
        binding = bindings[stem]
        guard.reserve_call(work1, f"judgment-{stem}-a1", harness, timeout,
                           {"atomic_scope": (binding["atom_id"], binding["case_id"]),
                            "scenario_ids": [binding["scenario_id"]]})
        (work1 / "slots" / f"{stem}.json").write_text(
            json.dumps(_complete_slot(bindings, stem)))
    # The casualty dispatched once and died of the infra outage; the unsent
    # slot never dispatched and has NO file (the driver's own contract).
    guard.reserve_call(work1, f"judgment-{casualty_stem}-a1", harness, timeout,
                       {"atomic_scope": (bindings[casualty_stem]["atom_id"],
                                         bindings[casualty_stem]["case_id"]),
                        "scenario_ids": [bindings[casualty_stem]["scenario_id"]]})
    (work1 / "slots" / f"{casualty_stem}.json").write_text(
        json.dumps(_casualty_slot(bindings, casualty_stem)))
    (work1 / "resume-status.json").write_text(json.dumps(
        {"status": "PAUSED", "planned_slots": len(parent1["_slots"]),
         "completed_slots": len(sendable) - 2,
         "unsent_slots": [f"{unsent_stem}.json"],
         "interruption": {"kind": "service", "slot": f"{unsent_stem}.json"}}))
    guard.mark_judgment_failure(key1, "service")
    # The judgment-failed parent's partial slots verify against the
    # casualty contract (completed + casualty + gated + unsent = planned).
    guard.verify_judgments(work1, _FakeFull(work1))
    state1 = guard.state["parents"][key1]
    assert state1["judgment_unsent_slots"] == [unsent_stem]
    assert state1["judgment_casualty_slots"] == [casualty_stem]
    assert state1["failed"] == "judgment_failure:service"
    # Parent 2 still runs to completion - the batch was never latched.
    guard.reserve_call(work2, "review-1", harness, timeout, {})
    guard.mark_review(work2, True)
    write_trigger_runtime(work2, [TRIG_SCENARIOS[name]["row"]()
                                  for name in TRIG_SCENARIOS])
    guard.mark_capture(work2, None)
    parent2 = next(p for p in profile["parents"]
                   if f"{p['task']}/{p['parent']}" == key2)
    gated2 = set(guard.state["parents"][key2]["not_triggered_slots"])
    for stem in parent2["_slots"]:
        if stem in gated2:
            continue
        binding = parent2["_slot_bindings"][stem]
        guard.reserve_call(work2, f"judgment-{stem}-a1", harness, timeout,
                           {"atomic_scope": (binding["atom_id"], binding["case_id"]),
                            "scenario_ids": [binding["scenario_id"]]})
        (work2 / "slots" / f"{stem}.json").write_text(
            json.dumps(_complete_slot(parent2["_slot_bindings"], stem)))
    guard.verify_judgments(work2, _FakeFull(work2))
    # Post-run: the judgment-failed parent carries the driver's local-outage
    # record with no parent-level slot accounting; its ledger equals the
    # whitelist minus gated minus the unsent queue.
    (work1 / "validation-status.json").write_text(json.dumps(
        {"status": "NEEDS_RETRY", "parent_id": "H91",
         "error_type": "JudgeInfrastructureInterrupted",
         "error": "Judge infrastructure interrupted: {'kind': 'service', ...}"}))
    guard.verify_run_completion(key1, work1)
    guard.verify_run_ledger(key1)
    (work2 / "validation-status.json").write_text(json.dumps(
        {"status": "NEEDS_RETRY", "parent_id": "H92",
         "planned_slots": len(parent2["_slots"]),
         "completed_slots": len(parent2["_slots"]) - len(gated2)}))
    guard.verify_run_completion(key2, work2)
    guard.verify_run_ledger(key2)
    guard.finalize_terminal_status()
    assert guard.state["status"] == "PARTIAL_COMPLETED_WITH_FAILURES"
    assert guard.state["completion"]["parent_terminals"] == {
        key1: "JUDGMENT_FAILED", key2: "COMPLETED"}
    assert [row["parent"] for row in guard.state["judgment_failures"]] == [key1]
    # No judgment work hides under the skip: a fake COMPLETED accounting is
    # refused, and so is a casualty slot without its infra marker.
    (work1 / "validation-status.json").write_text(json.dumps(
        {"status": "COMPLETED", "parent_id": "H91", "planned_slots": 12,
         "completed_slots": 12}))
    with pytest.raises(T.Stopped, match="zero judgment accounting"):
        guard.verify_run_completion(key1, work1)


def test_judge_wrapper_infra_kinds_split_per_parent_vs_latch(tmp_path):
    """(h) The guarded judge_checkpoint interception point: a
    JudgeInfrastructureInterrupted of the driver's local-outage family
    (service/rate_limit) is owned per-parent - the guard stays live, the
    failure lands in judgment_failures - while a credential-class kind
    (auth) still latches the batch stop (the driver stops the shared
    credentials pool-wide for those), as does every non-infra exception."""
    profile = make_review_skip_profile(tmp_path)
    guard = make_guard(profile, tmp_path)
    key1, key2 = "T900/H91", "T900/H92"
    work1 = guard.work_dir(key1)

    class Infra(RuntimeError):
        def __init__(self, kind):
            self.kind = kind
            super().__init__(f"Judge infrastructure interrupted: kind={kind}")

    pending = {}

    async def failing_judge(work, frozen, limiter, **kwargs):
        raise pending["error"]

    driver = SimpleNamespace(
        import_prebuilt_candidate=lambda *a, **k: None, execute_plan=None,
        invoke_json=None, judge_checkpoint=failing_judge,
        getpass=SimpleNamespace(getpass=None))
    full = SimpleNamespace(JudgeInfrastructureInterrupted=Infra,
                           retained_judgment=None, invoke_json=None)
    scene = SimpleNamespace(invoke_json=None)
    frozen = {"manifest": {"policy": {"max_attempts": 1}}}
    set_stage(guard, key1, channel_gate=True)
    set_stage(guard, key2, channel_gate=True)
    with T.guarded_runner(profile, (driver, full, scene), guard):
        wrapped = driver.judge_checkpoint
        # service: per-parent skip, guard stays live.
        pending["error"] = Infra("service")
        with pytest.raises(Infra):
            asyncio.run(wrapped(work1, frozen, None))
        assert guard.state["parents"][key1]["failed"] == "judgment_failure:service"
        assert guard.state["judgment_failures"] == [
            {"parent": key1, "stage": "judgment",
             "failure": "judgment_failure:service"}]
        assert guard.state["status"] == "RESERVED_NO_REFUND"
        assert guard.state["first_failure"] is None
        # rate_limit: same local-outage family.
        pending["error"] = Infra("rate_limit")
        with pytest.raises(Infra):
            asyncio.run(wrapped(guard.work_dir(key2), frozen, None))
        assert guard.state["parents"][key2]["failed"] == "judgment_failure:rate_limit"
        assert guard.state["first_failure"] is None
    # auth: credential class - the latch is preserved.
    guard2 = make_guard(profile, tmp_path, "g2")
    set_stage(guard2, key1, channel_gate=True)
    pending["error"] = Infra("auth")
    with T.guarded_runner(profile, (driver, full, scene), guard2):
        with pytest.raises(Infra):
            asyncio.run(driver.judge_checkpoint(guard2.work_dir(key1), frozen, None))
        assert guard2.state["status"] == "STOPPED_NO_REFUND"
        assert "judge: Infra" in guard2.state["first_failure"]
        assert guard2.state["judgment_failures"] == []
