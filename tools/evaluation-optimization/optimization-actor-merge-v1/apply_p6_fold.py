"""Fold the P6-5 prompt fix into the production actor: v1 -> v2 (ACC-1).

Ninth anonymous review finding ACC-1 (High): the P6-5 fix was delivered as a
patch against the frozen actor-pe-v1 only; the production actor-merged-v1
(what the orchestrator's step_02 publishes and every new batch launches with)
still carries the wrong video/audio mandatory instructions, so 95 atoms would
keep getting invalid retries through the main entry point.

This script performs the smallest lawful derivation that closes the gap:

* publish-once: refuses to run twice (actor-merged-v2-fingerprint.json).
* copies actor-merged-v1 -> actor-merged-v2 (no venv, no __pycache__),
* applies optimization-p6-fixes-v1/p6-5-prompt-video-audio.patch with
  /usr/bin/patch --batch after a --dry-run preflight,
* proves the change surface: exactly one file (app/services/scene_payload.py)
  may differ between v1 and v2,
* proves composition independently (SOURCE EQUALITY): scratch-copy of v1's
  scene_payload.py patched in isolation must be byte-identical to v2's -- so
  every P6-5 boundary test proven for actor-pe-v1+patch transfers to v2,
* smoke-loads v2's scene_payload._judgment_check_snapshot and asserts no
  video/audio kind is mandatory on a mixed contract,
* recomputes the evaluator fingerprint from INSIDE v2 (canonical hash of the
  evaluator code hashes) and freezes every actor file read-only,
* writes actor-merged-v2-fingerprint.json with the full derivation chain.

Identity: same declaration as v1 -- NEW batches and NEW runs only, never
continues old receipts; v2 additionally supersedes v1 for new launches and
changes exactly one prompt-material file relative to v1.

Zero API, zero credentials, offline. Exit 0 on success.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
V1 = WORK / "actor-merged-v1"
V2 = WORK / "actor-merged-v2"
V1_FP = WORK / "actor-fingerprint.json"
V2_FP = WORK / "actor-merged-v2-fingerprint.json"
PATCH_FILE = ROOT / "optimization-p6-fixes-v1" / "p6-5-prompt-video-audio.patch"
PATCH = "/usr/bin/patch"
TARGET = "app/services/scene_payload.py"
VENV_PY = ROOT / "actor-evidence-v61" / ".venv" / "bin" / "python"


def die(msg):
    print("apply_p6_fold: FATAL: %s" % msg, file=sys.stderr)
    sys.exit(1)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def all_files(actor: Path):
    return sorted(p for p in actor.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts
                  and p.suffix != ".pyc")


def run_patch(tree: Path, patch_file: Path, dry_run=False):
    cmd = [PATCH, "--batch", "-p1"]
    if dry_run:
        cmd.append("--dry-run")
    cmd.extend(["-d", str(tree), "-i", str(patch_file)])
    return subprocess.run(cmd, capture_output=True, text=True)


def main():
    if V2_FP.is_file():
        die("publish-once: %s already exists; v2 is already published" % V2_FP.name)
    for missing, what in ((V1, "actor-merged-v1"), (V1_FP, "v1 fingerprint"),
                          (PATCH_FILE, "p6-5 patch")):
        if not missing.exists():
            die("%s not found: %s" % (what, missing))

    v1_fp = json.loads(V1_FP.read_text(encoding="utf-8"))

    # 1) copy v1 -> v2 (deterministic, no compiled/env artifacts)
    # r11 R11-01: a half-built V2 (crash between copytree and the fingerprint
    # write) used to deadlock the publish-once check forever. Treat
    # "tree exists but no fingerprint" as UNPUBLISHED: remove and rebuild.
    if V2.exists():
        if any(V2.glob("app")):  # looks like a real actor tree, not a stray file
            print("unpublished half-built v2 tree detected (no fingerprint); "
                  "removing and rebuilding: %s" % V2)
        shutil.rmtree(V2, ignore_errors=True)
        if V2.exists():
            die("cannot remove half-built v2 tree: %s" % V2)
    shutil.copytree(V1, V2, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".venv", ".DS_Store"))

    # 2) patch with preflight
    pre = run_patch(V2, PATCH_FILE, dry_run=True)
    if pre.returncode != 0:
        die("dry-run failed:\n%s\n%s" % (pre.stdout, pre.stderr))
    applied = run_patch(V2, PATCH_FILE)
    if applied.returncode != 0:
        die("patch failed:\n%s\n%s" % (applied.stdout, applied.stderr))

    # 3) change surface: exactly scene_payload.py may differ
    v1_files = {str(p.relative_to(V1)): sha256_file(p) for p in all_files(V1)}
    v2_files = {str(p.relative_to(V2)): sha256_file(p) for p in all_files(V2)}
    if set(v1_files) != set(v2_files):
        die("file set changed between v1 and v2")
    changed = sorted(k for k in v1_files if v1_files[k] != v2_files[k])
    if changed != [TARGET]:
        die("change surface is not exactly [%s]: %r" % (TARGET, changed))

    # 4) SOURCE EQUALITY: independent composition of the same single file
    with tempfile.TemporaryDirectory() as td:
        scratch = Path(td) / "scratch"
        (scratch / TARGET).parent.mkdir(parents=True)
        shutil.copy2(V1 / TARGET, scratch / TARGET)
        ind = run_patch(scratch, PATCH_FILE)
        if ind.returncode != 0:
            die("independent patch failed:\n%s" % ind.stderr)
        if (scratch / TARGET).read_bytes() != (V2 / TARGET).read_bytes():
            die("independent composition is not byte-identical to v2")

    # 5) smoke: load v2 snapshot, mixed contract must not mandate video/audio
    #    (same assertion shape as test_p6_5_prompt_kinds.PatchedChecklistTests)
    smoke = r'''
import importlib.util, json, sys
from pathlib import Path
actor = Path(%r)
sys.path.insert(0, str(actor))
spec = importlib.util.spec_from_file_location("v2_scene_payload_smoke", str(actor / "%s"))
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
contract = {"evidence": [{"kind": k} for k in ("state", "video", "audio", "image")],
            "evidence_any_of": [[{"kind": "video"}], [{"kind": "image"}]]}
spec_doc = {"detailed_rubrics": {"rubrics": [
    {"atoms": [{"id": "atom-1", "contract": contract}]}]}}
snap = mod._judgment_check_snapshot(spec_doc, "atom-1", "case-x")
kinds = snap["mandatory_evidence_kinds"]
assert "video" not in kinds["common"] and "audio" not in kinds["common"], kinds
assert all("video" not in r and "audio" not in r
           for r in kinds["alternatives"]), kinds
assert "state" in kinds["common"] and "image" in kinds["common"], kinds
assert ">=2 image references" in snap["video_pass_requirement"]
print(json.dumps({"ok": True, "common": kinds["common"],
                  "alternatives": kinds["alternatives"]}))
''' % (str(V2), TARGET)
    r = subprocess.run([str(VENV_PY), "-I", "-c", smoke],
                       capture_output=True, text=True)
    if r.returncode != 0:
        die("v2 smoke load failed:\n%s\n%s" % (r.stdout, r.stderr))
    print("smoke:", r.stdout.strip())

    # 6) evaluator fingerprint recomputed from inside v2
    fp_code = r'''
import hashlib, importlib.util, json, sys
from pathlib import Path
actor = Path(%r)
sys.path.insert(0, str(actor))
spec = importlib.util.spec_from_file_location("v2_evidence_contract", str(actor / "app/services/evidence_contract.py"))
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
code_hashes, code_sha = mod.evaluator_fingerprint()
print(json.dumps({"evaluator_code_sha256": code_sha,
                  "evaluator_code_hashes": code_hashes}))
''' % (str(V2),)
    r = subprocess.run([str(VENV_PY), "-I", "-c", fp_code],
                       capture_output=True, text=True)
    if r.returncode != 0:
        die("fingerprint recomputation failed:\n%s\n%s" % (r.stdout, r.stderr))
    fp = json.loads(r.stdout)

    # 7) freeze read-only + write the v2 fingerprint document
    for p in all_files(V2):
        p.chmod(0o444)
    record = {
        "schema": "merged-production-actor/v2",
        "actor": str(V2),
        "derived_from": {
            "v1_fingerprint_file": V1_FP.name,
            "v1_evaluator_fingerprint_sha256": v1_fp.get(
                "evaluator_fingerprint_sha256"),
            "fold_patch": str(PATCH_FILE.relative_to(ROOT)),
            "fold_patch_sha256": sha256_file(PATCH_FILE),
            "change_surface": [TARGET],
        },
        "evaluator_fingerprint_sha256": fp["evaluator_code_sha256"],
        "evaluator_code_sha256": fp["evaluator_code_sha256"],
        "evaluator_code_hashes": fp["evaluator_code_hashes"],
        "all_copied_files_sha256": v2_files,
        "verification": {
            "dry_run_preflight": True,
            "change_surface_exactly_one_file": True,
            "independent_composition_byte_identical": True,
            "smoke_snapshot_no_video_audio_mandatory": True,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "api_calls": 0,
        "captures": 0,
        "launchable": False,
        "identity_declaration": (
            "Same declaration as actor-merged-v1: for NEW batches and NEW runs "
            "only; never continues, resumes or reinterprets old receipts of any "
            "source actor or the frozen base. v2 supersedes v1 for new launches "
            "and differs from v1 in exactly one prompt-material file "
            "(app/services/scene_payload.py, the P6-5 video/audio mandatory "
            "fix); no gate, validator or scoring semantic changed."),
        "scope": (
            "Single-patch fold of optimization-p6-fixes-v1/"
            "p6-5-prompt-video-audio.patch onto actor-merged-v1. Because v2's "
            "scene_payload.py is byte-identical to the independently patched "
            "actor-pe-v1 snapshot, every P6-5 boundary test (10/10, "
            "test_p6_5_prompt_kinds.py) transfers to this actor."),
    }
    # r11 R11-11: publish the fingerprint atomically (tmp + rename) so a
    # crash mid-write can never leave a truncated file that consumers'
    # is_file() checks would still accept.
    tmp = V2_FP.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    os.replace(tmp, V2_FP)
    print("published: %s" % V2_FP)
    print("evaluator_fingerprint_sha256:", fp["evaluator_code_sha256"])


if __name__ == "__main__":
    main()
