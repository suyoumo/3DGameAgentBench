"""Fold the stream-transport fix into the production actor: v2 -> v3.

Motivation (v106/v107 forensics): the GLM anthropic gateway resets curl 56 on
judge calls whose connection stays silent past ~100s (capture and judgment
phases each lost one call; every sub-60s call survived). absorb-exp experiment
2 (diagnostic-absorb-exp/exp2-stream-probe.md) proved the same endpoint
streaming: SSE event streams reassembled into complete isomorphic messages,
better TTFB, 6/6 HTTP 200. This fold adds an opt-in SSE transport to the judge
transport layer only -- no scoring semantics change, default off with
byte-identical behavior.

Smallest lawful derivation (same pattern as apply_p6_fold.py v1 -> v2):

* publish-once: refuses to run twice (actor-merged-v3-fingerprint.json).
* copies actor-merged-v2 -> actor-merged-v3 (no venv, no __pycache__), makes
  the tree writable for patching and re-freezes it read-only afterwards,
* applies deepseek_judge-stream-transport.patch with /usr/bin/patch --batch
  after a --dry-run preflight,
* proves the change surface: exactly one file (app/services/deepseek_judge.py)
  may differ between v2 and v3,
* proves composition independently (SOURCE EQUALITY): scratch-copy of v2's
  deepseek_judge.py patched in isolation must be byte-identical to v3's,
* smoke: loads v3's deepseek_judge and asserts (a) default-off construction is
  unchanged and (b) the SSE reassembly rebuilds an isomorphic message from the
  exp2 real-value wire under the stream switch,
* recomputes the evaluator fingerprint from INSIDE v3 and freezes every file
  read-only,
* writes actor-merged-v3-fingerprint.json atomically with the derivation chain.

Identity: NEW batches and NEW runs only, never continues old receipts; v3
supersedes v2 for new launches and differs in exactly one transport-layer file
(default-off opt-in JUDGE_USE_STREAM=1; judgments remain byte-identical with
the switch unset).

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
V2 = ROOT / "optimization-actor-merge-v1" / "actor-merged-v2"
V2_FP = ROOT / "optimization-actor-merge-v1" / "actor-merged-v2-fingerprint.json"
V3 = WORK / "actor-merged-v3"
V3_FP = WORK / "actor-merged-v3-fingerprint.json"
PATCH_FILE = WORK / "deepseek_judge-stream-transport.patch"
PATCH = "/usr/bin/patch"
TARGET = "app/services/deepseek_judge.py"
VENV_PY = ROOT / "actor-evidence-v61" / ".venv" / "bin" / "python"


def die(msg):
    print("apply_stream_fold: FATAL: %s" % msg, file=sys.stderr)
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


# Smoke executed with v3 on sys.path: default-off unchanged + stream reassembly.
SMOKE = r'''
import importlib.util, json, sys
from pathlib import Path
actor = Path(%r)
sys.path.insert(0, str(actor))
spec = importlib.util.spec_from_file_location("v3_deepseek_judge_smoke", str(actor / "%s"))
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)

# (a) default off: no stream switch leaks into request parameters or transport
for key in list(__import__("os").environ):
    if key.startswith(("JUDGE_", "DEEPSEEK_")):
        del __import__("os").environ[key]
__import__("os").environ.update(JUDGE_API_PROTOCOL="anthropic", JUDGE_API_KEY="smoke",
                                JUDGE_USE_CURL="1")
parameters = mod.generation_request_parameters("GLM-5.3-FlashX")
assert parameters["stream"] is False, parameters

# (b) stream on: SSE reassembly rebuilds the isomorphic non-stream message from
#     the exp2 1MB real-value wire (event census, usage, stop reason, text).
def sse(event, obj=None):
    data = "" if obj is None else json.dumps(obj, separators=(",", ":"))
    return ("event: " + event + "\ndata: " + data + "\n\n").encode()

wire = b"".join([
    sse("message_start", {"message": {"id": "msg_exp2_1mb", "type": "message",
        "role": "assistant", "model": "GLM-5.3-FlashX", "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 252416, "output_tokens": 1}}}),
    sse("ping"),
    sse("content_block_start", {"index": 0, "content_block": {"type": "thinking", "thinking": ""}}),
    sse("content_block_delta", {"index": 0, "delta": {"type": "thinking_delta", "thinking": "t"}}),
    sse("content_block_stop", {"index": 0}),
    sse("content_block_start", {"index": 1, "content_block": {"type": "text", "text": ""}}),
    sse("content_block_delta", {"index": 1, "delta": {"type": "text_delta", "text": "{"}}),
    sse("content_block_delta", {"index": 1, "delta": {"type": "text_delta",
        "text": "\"ok\":true,\"probe\":\"stream-transport\",\"repeats\":25}"}}),
    sse("content_block_stop", {"index": 1}),
    sse("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None},
        "usage": {"input_tokens": 6, "output_tokens": 73,
                  "cache_read_input_tokens": 252416,
                  "server_tool_use": {"web_search_requests": 0}, "service_tier": "standard"}}),
    sse("message_stop"),
])
message = mod._reassemble_sse_message(wire)
assert message["type"] == "message" and message["role"] == "assistant"
assert message["stop_reason"] == "end_turn"
assert [b["type"] for b in message["content"]] == ["thinking", "text"]
assert mod.anthropic_response_text(message) == '{"ok":true,"probe":"stream-transport","repeats":25}'
assert message["usage"]["output_tokens"] == 73 and message["usage"]["input_tokens"] == 6

# (c) incomplete streams stay loud transport failures, never verdicts
try:
    mod._reassemble_sse_message(wire[:-len(sse("message_stop"))])
    raise SystemExit("smoke: truncated stream unexpectedly reassembled")
except mod._TransportFailure:
    pass
print(json.dumps({"ok": True, "default_stream": parameters["stream"],
                  "reassembled_stop_reason": message["stop_reason"],
                  "reassembled_usage_input": message["usage"]["input_tokens"]}))
''' % (str(V3), TARGET)

FINGERPRINT = r'''
import hashlib, importlib.util, json, sys
from pathlib import Path
actor = Path(%r)
sys.path.insert(0, str(actor))
spec = importlib.util.spec_from_file_location("v3_evidence_contract", str(actor / "app/services/evidence_contract.py"))
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
code_hashes, code_sha = mod.evaluator_fingerprint()
print(json.dumps({"evaluator_code_sha256": code_sha,
                  "evaluator_code_hashes": code_hashes}))
''' % (str(V3),)


def main():
    if V3_FP.is_file():
        die("publish-once: %s already exists; v3 is already published" % V3_FP.name)
    for missing, what in ((V2, "actor-merged-v2"), (V2_FP, "v2 fingerprint"),
                          (PATCH_FILE, "stream transport patch")):
        if not missing.exists():
            die("%s not found: %s" % (what, missing))

    v2_fp = json.loads(V2_FP.read_text(encoding="utf-8"))

    # 1) copy v2 -> v3 (deterministic; a half-built v3 without fingerprint is
    #    unpublished and gets rebuilt, same guard as the v1->v2 fold)
    if V3.exists():
        if any(V3.glob("app")):
            print("unpublished half-built v3 tree detected (no fingerprint); "
                  "removing and rebuilding: %s" % V3)
        shutil.rmtree(V3, ignore_errors=True)
        if V3.exists():
            die("cannot remove half-built v3 tree: %s" % V3)
    shutil.copytree(V2, V3, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".venv", ".DS_Store"))
    # v2 ships read-only; make the copy patchable now, freeze again at the end.
    for path in all_files(V3):
        path.chmod(0o644)

    # 2) patch with preflight
    pre = run_patch(V3, PATCH_FILE, dry_run=True)
    if pre.returncode != 0:
        die("dry-run failed:\n%s\n%s" % (pre.stdout, pre.stderr))
    applied = run_patch(V3, PATCH_FILE)
    if applied.returncode != 0:
        die("patch failed:\n%s\n%s" % (applied.stdout, applied.stderr))

    # 3) change surface: exactly deepseek_judge.py may differ
    v2_files = {str(p.relative_to(V2)): sha256_file(p) for p in all_files(V2)}
    v3_files = {str(p.relative_to(V3)): sha256_file(p) for p in all_files(V3)}
    if set(v2_files) != set(v3_files):
        die("file set changed between v2 and v3")
    changed = sorted(k for k in v2_files if v2_files[k] != v3_files[k])
    if changed != [TARGET]:
        die("change surface is not exactly [%s]: %r" % (TARGET, changed))

    # 4) SOURCE EQUALITY: independent composition of the same single file
    with tempfile.TemporaryDirectory() as td:
        scratch = Path(td) / "scratch"
        (scratch / TARGET).parent.mkdir(parents=True)
        shutil.copy2(V2 / TARGET, scratch / TARGET)
        scratch_target = scratch / TARGET
        scratch_target.chmod(0o644)
        ind = run_patch(scratch, PATCH_FILE)
        if ind.returncode != 0:
            die("independent patch failed:\n%s" % ind.stderr)
        if (scratch / TARGET).read_bytes() != (V3 / TARGET).read_bytes():
            die("independent composition is not byte-identical to v3")

    # 5) smoke: default-off unchanged + stream reassembly on the exp2 wire
    r = subprocess.run([str(VENV_PY), "-I", "-c", SMOKE],
                       capture_output=True, text=True)
    if r.returncode != 0:
        die("v3 smoke failed:\n%s\n%s" % (r.stdout, r.stderr))
    print("smoke:", r.stdout.strip())

    # 6) evaluator fingerprint recomputed from inside v3
    r = subprocess.run([str(VENV_PY), "-I", "-c", FINGERPRINT],
                       capture_output=True, text=True)
    if r.returncode != 0:
        die("fingerprint recomputation failed:\n%s\n%s" % (r.stdout, r.stderr))
    fp = json.loads(r.stdout)

    # 7) freeze read-only + publish the v3 fingerprint atomically
    for p in all_files(V3):
        p.chmod(0o444)
    record = {
        "schema": "merged-production-actor/v3",
        "actor": str(V3),
        "derived_from": {
            "v2_fingerprint_file": str(V2_FP.relative_to(ROOT)),
            "v2_evaluator_fingerprint_sha256": v2_fp.get(
                "evaluator_fingerprint_sha256"),
            "fold_patch": str(PATCH_FILE.relative_to(ROOT)),
            "fold_patch_sha256": sha256_file(PATCH_FILE),
            "change_surface": [TARGET],
        },
        "evaluator_fingerprint_sha256": fp["evaluator_code_sha256"],
        "evaluator_code_sha256": fp["evaluator_code_sha256"],
        "evaluator_code_hashes": fp["evaluator_code_hashes"],
        "all_copied_files_sha256": v3_files,
        "verification": {
            "dry_run_preflight": True,
            "change_surface_exactly_one_file": True,
            "independent_composition_byte_identical": True,
            "smoke_default_off_stream_false": True,
            "smoke_sse_reassembly_isomorphic_message": True,
        },
        "offline_test_evidence": {
            "stream_suite": "optimization-stream-transport-v1/test_stream_transport.py "
                            "(19 tests against the isolated patched copy, all passing)",
            "regression_atomic": 352,
            "regression_certification": 137,
            "judge_suites": "tests/test_deepseek_judge.py + tests/test_anthropic_judge.py = 73 passed",
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "api_calls": 0,
        "captures": 0,
        "launchable": False,
        "identity_declaration": (
            "Same declaration as actor-merged-v2: for NEW batches and NEW runs "
            "only; never continues, resumes or reinterprets old receipts of any "
            "source actor or the frozen base. v3 supersedes v2 for new launches "
            "and differs from v2 in exactly one transport-layer file "
            "(app/services/deepseek_judge.py): an opt-in JUDGE_USE_STREAM=1 SSE "
            "transport for anthropic-protocol curl calls whose reassembled "
            "message is isomorphic to the non-stream response. With the switch "
            "unset (default) the module is byte-for-byte behaviorally identical "
            "to v2; no gate, validator, prompt material or scoring semantic "
            "changed."),
        "scope": (
            "Single-patch fold of optimization-stream-transport-v1/"
            "deepseek_judge-stream-transport.patch onto actor-merged-v2. "
            "Motivation: v106/v107 GLM gateway curl-56 resets on judge "
            "connections silent past ~100s; absorb-exp exp2 proved SSE "
            "streaming viable on the same endpoint. Verification evidence is "
            "recorded in optimization-stream-transport-v1/ (regression-*.xml, "
            "test_stream_transport.py)."),
    }
    tmp = V3_FP.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    os.replace(tmp, V3_FP)
    print("published: %s" % V3_FP)
    print("evaluator_fingerprint_sha256:", fp["evaluator_code_sha256"])


if __name__ == "__main__":
    main()
