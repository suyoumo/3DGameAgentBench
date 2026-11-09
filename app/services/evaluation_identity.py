"""Immutable identities for diagnostic evaluation runs and their cached judgments."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from app.services.evidence_contract import canonical_hash, evaluator_fingerprint
from app.services.scene_harness import digest_files


def checked_repeats(config):
    repeats = config.get("repeats", 2)
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 2:
        raise ValueError("repeats must be an integer >= 2")
    if config.get("accepted_cache_models"):
        raise ValueError("cross-model cache import is unsupported; use a separate output directory")
    return repeats


def evidence_identity(evidence_dir, evidence):
    """Hash actual files, never trust a stored evidence digest as the cache key."""
    evidence_dir = Path(evidence_dir).resolve()
    images = {}
    for snapshot in evidence.get("snapshots", []):
        name = snapshot["path"]
        path = (evidence_dir / "screenshots" / name).resolve()
        if not path.is_relative_to(evidence_dir / "screenshots"):
            raise ValueError("screenshot path escapes evidence directory")
        images[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return canonical_hash({"document": evidence, "image_sha256": images})


def source_identity(config, evidence=None):
    if not config.get("source"):
        return (evidence or {}).get("source_file_hashes", {}), "evidence_only"
    source = Path(config["source"]).resolve()
    output = Path(config["output"]).resolve()
    if output.is_relative_to(source):
        raise ValueError("evaluation output must be outside the source directory")
    hashes = digest_files(source)
    declared = (evidence or {}).get("source_file_hashes")
    if evidence is not None and declared != hashes:
        raise ValueError("evidence is bound to different source files; capture new evidence")
    return hashes, "verified"


def build_identity(config, spec_raw, prompt, code_sha256, source_hashes, *,
                   source_verification="verified", evidence_sha256=None, plan_sha256=None):
    effective = {key: value for key, value in config.items()
                 if key not in {"output", "source", "specification", "evidence_dir", "plan",
                                "action_plan", "capture", "action_plan_metadata", "api_key", "access_token"}}
    effective.update(judge_model=config.get("judge_model", "deepseek-flash"),
                     repeats=checked_repeats(config), timeout=config.get("timeout", 900),
                     workers=config.get("workers", 4), scope_evidence_by_atom=config.get("scope_evidence_by_atom", False))
    # Include transport semantics, not secrets. Hash the endpoint rather than publishing it.
    from app.services.deepseek_judge import DEFAULT_BASE_URL, MAX_OUTPUT_TOKENS
    endpoint = os.environ.get("JUDGE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL)
    provider = {"endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
                "max_output_tokens": int(os.environ.get("JUDGE_MAX_OUTPUT_TOKENS", MAX_OUTPUT_TOKENS)),
                "disable_thinking": os.environ.get("JUDGE_DISABLE_THINKING", ""),
                "reasoning_effort": os.environ.get("JUDGE_REASONING_EFFORT", ""),
                "transport": os.environ.get("JUDGE_TRANSPORT", ""),
                "use_curl": os.environ.get("JUDGE_USE_CURL", "")}
    action_sha = (hashlib.sha256(Path(config["action_plan"]).read_bytes()).hexdigest()
                  if config.get("action_plan") else None)
    identity = {"schema": "evaluation-run-identity/v1", "effective_config": effective,
                "specification_sha256": hashlib.sha256(spec_raw).hexdigest(),
                "source_file_hashes": source_hashes, "source_verification": source_verification,
                "evidence_sha256": evidence_sha256, "evaluation_plan_sha256": plan_sha256,
                "action_plan_sha256": action_sha, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                "evaluator_code_sha256": code_sha256, "provider": provider}
    return identity | {"identity_sha256": canonical_hash(identity)}


def bind_output(output, identity):
    """Reject changed or legacy runs before writing prompts, manifests, or results."""
    output = Path(output)
    path = output / "run-identity.json"
    if path.exists():
        if json.loads(path.read_text()) != identity:
            raise ValueError("evaluation identity changed; use a new output directory")
        return
    if (output / "manifest.json").exists() or (output / "result.json").exists() or any(output.rglob("judgment*.json")):
        raise ValueError("legacy cache has no immutable identity; use a new output directory")
    output.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(identity, ensure_ascii=False, indent=2) + "\n")


def immutable_text(path, text):
    path = Path(path)
    if path.exists():
        if path.read_text(encoding="utf-8") != text:
            raise ValueError("cached prompt differs from its run identity; use a new output directory")
    else:
        path.write_text(text, encoding="utf-8")


def cached_response(path, identity, prompt):
    if not Path(path).exists():
        return None
    document = json.loads(Path(path).read_text())
    expected = {"run_identity_sha256": identity["identity_sha256"],
                "input_prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}
    if any(document.get(key) != value for key, value in expected.items()):
        raise ValueError("cached judgment identity mismatch; use a new output directory")
    return document


def cache_metadata(identity, prompt):
    return {"run_identity_sha256": identity["identity_sha256"],
            "input_prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}


def assert_inputs_unchanged(config, spec_raw, code_sha256, source_hashes, evidence_dir=None, evidence_sha256=None, *, identity=None, prompt=None):
    if Path(config["specification"]).read_bytes() != spec_raw or evaluator_fingerprint()[1] != code_sha256:
        raise ValueError("specification or evaluator changed during evaluation; results were not published")
    if config.get("source") and digest_files(Path(config["source"]).resolve()) != source_hashes:
        raise ValueError("source changed during evaluation; results were not published")
    if evidence_dir is not None:
        current = json.loads((Path(evidence_dir) / "evidence.json").read_text())
        if evidence_identity(evidence_dir, current) != evidence_sha256:
            raise ValueError("evidence changed during evaluation; results were not published")
    if identity is not None:
        plan_sha = (hashlib.sha256(Path(config["plan"]).read_bytes()).hexdigest()
                    if config.get("plan") else identity["evaluation_plan_sha256"])
        current_identity = build_identity(config, spec_raw, prompt, code_sha256, source_hashes,
                                          source_verification=identity["source_verification"],
                                          evidence_sha256=evidence_sha256, plan_sha256=plan_sha)
        if current_identity != identity:
            raise ValueError("plan, prompt or effective configuration changed during evaluation; results were not published")
