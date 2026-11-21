"""Named recovery allowances for verified acquisition failures and reused interruptions."""
import json
from pathlib import Path
import re

from app.services.evidence_contract import canonical_hash, file_sha256
from app.services.judge_provenance import atomic_write_json


INFRASTRUCTURE_KINDS = {"service", "rate_limit", "auth", "quota", "usage_limit", "access_denied", "binary_missing"}


def is_infrastructure_failure(process):
    """Read archived transport status, never a model's explanation or verdict."""
    if process.get("status") != "failed":
        return False
    return (process.get("error_kind") in INFRASTRUCTURE_KINDS
            or str(process.get("error", "")).startswith(
                ("_TransportFailure:", "URLError:", "TimeoutError:")))


def interrupted_reused_call(work, stage, name, path, process, verify_reuse):
    if (process.get("status") != "running" or verify_reuse is None
            or not (work / f"{stage}-reuse.json").exists()):
        return None
    digest = file_sha256(path)
    for link in verify_reuse():
        references = link["files"]
        reuse_digest = references.get(f"{stage}-reuse.json")
        if reuse_digest is not None and references.get(path.name) == digest:
            return {"name": name, "sha256": digest, "stage_reuse_sha256": reuse_digest}
    raise ValueError("Acquisition recovery running attempt is not in the verified reuse chain")


def stage_attempt_limits(work, stage, identity, *, session=None, extra_attempts=3,
                         verify_attempt, verify_reuse=None):
    """Retain consumed attempts; grant a named recovery only once per stage."""
    work = Path(work)
    base = identity["policy"]["max_attempts"]
    if (stage not in {"build", "review"} or type(base) is not int or base < 1
            or type(extra_attempts) is not int or extra_attempts < 0
            or (session is not None and extra_attempts == 0)):
        raise ValueError("Invalid acquisition retry allowance")
    bound = {key: identity[key] for key in ("prompt", "policy", "parameters", "inputs", "source")}
    # A scheduling-only migration keeps the same consumed provider attempts.
    bound["policy"] = {key: value for key, value in identity["policy"].items() if key not in {
        "concurrency", "browser_concurrency", "parent_concurrency", "requests_per_minute",
        "timeout_seconds", "max_output_tokens_ceiling"}}
    scope = canonical_hash(bound)
    scopes = {scope}
    if (identity["parameters"].get("max_tokens") == 65536
            and identity["policy"].get("max_output_tokens", 65536) == 65536):
        legacy = json.loads(json.dumps(bound))
        legacy["parameters"]["max_tokens"] = 32768
        if "max_output_tokens" in legacy["policy"]:
            legacy["policy"]["max_output_tokens"] = 32768
        scopes.add(canonical_hash(legacy))
    allowance = base
    directory = work / "stage-retry-budgets"
    receipts = {}
    for path in sorted(directory.glob(f"{stage}-*.json")):
        receipt = json.loads(path.read_text())
        if (receipt.get("schema") != "artifact-stage-retry/v1"
                or receipt.get("stage") != stage or receipt.get("scope_sha256") not in scopes
                or not isinstance(receipt.get("session"), str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", receipt["session"])
                or path.name != f"{stage}-{receipt['session']}.json"
                or receipt.get("base_max_attempts") != base
                or type(receipt.get("previous_allowance")) is not int
                or receipt["previous_allowance"] < base
                or type(receipt.get("allowance")) is not int or receipt["allowance"] < base
                or type(receipt.get("extra_attempts")) is not int or receipt["extra_attempts"] < 1):
            raise ValueError("Acquisition retry receipt belongs to different inputs or budget")
        failed = receipt.get("failed_process")
        interrupted = receipt.get("interrupted_reused_call")
        if failed is not None and interrupted is not None:
            raise ValueError("Acquisition retry has ambiguous recovery evidence")
        evidence = failed if failed is not None else interrupted
        if evidence is not None:
            name = evidence["name"]
            if not re.fullmatch(re.escape(stage) + r"-[1-9]\d*", name):
                raise ValueError("Acquisition retry has an invalid attempt")
            verify_attempt(name)
            process_path = work / f"{name}-process.json"
            process = json.loads(process_path.read_text())
            if file_sha256(process_path) != evidence["sha256"]:
                raise ValueError("Acquisition recovery evidence changed")
            if interrupted is not None:
                if interrupted_reused_call(
                        work, stage, name, process_path, process, verify_reuse) != evidence:
                    raise ValueError("Acquisition recovery interruption evidence changed")
            elif not is_infrastructure_failure(process):
                raise ValueError("Acquisition recovery failure evidence changed")
        elif receipt["allowance"] != receipt.get("previous_allowance"):
            raise ValueError("Acquisition retry lacks verified recovery evidence")
        if receipt["allowance"] != receipt.get("previous_allowance", 0) + (
                receipt["extra_attempts"] if evidence is not None else 0):
            raise ValueError("Acquisition retry allowance changed")
        allowance = max(allowance, receipt["allowance"])
        receipts[path.name] = receipt
    if session is None:
        return allowance
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", session):
        raise ValueError("Retry session needs a short filename-safe identifier")
    filename = f"{stage}-{session}.json"
    if filename in receipts:
        if receipts[filename]["extra_attempts"] != extra_attempts:
            raise ValueError("Existing acquisition recovery has a different allowance")
        return allowance
    processes = []
    for path in work.glob(f"{stage}-*-process.json"):
        name = path.name.removesuffix("-process.json")
        match = re.fullmatch(re.escape(stage) + r"-([1-9]\d*)", name)
        if match is None:
            raise ValueError("Acquisition recovery found an invalid attempt")
        verify_attempt(name)
        processes.append((int(match[1]), name, path, json.loads(path.read_text())))
    failed, interrupted = None, None
    if processes and not any(row[3].get("status") == "completed" for row in processes):
        _, name, path, process = max(processes)
        if is_infrastructure_failure(process):
            failed = {"name": name, "sha256": file_sha256(path)}
        else:
            interrupted = interrupted_reused_call(work, stage, name, path, process, verify_reuse)
    evidence = failed if failed is not None else interrupted
    receipt = {
        "schema": "artifact-stage-retry/v1", "session": session, "stage": stage,
        "scope_sha256": scope, "base_max_attempts": base, "extra_attempts": extra_attempts,
        "previous_allowance": allowance,
        "allowance": allowance + (extra_attempts if evidence is not None else 0),
        "failed_process": failed, "interrupted_reused_call": interrupted,
    }
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write_json(directory / filename, receipt)
    return receipt["allowance"]
