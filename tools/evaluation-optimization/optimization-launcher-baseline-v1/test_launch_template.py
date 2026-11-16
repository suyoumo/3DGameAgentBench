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
