"""Named recovery allowances for verified acquisition transport failures."""
import json
from pathlib import Path
import re

from app.services.evidence_contract import canonical_hash, file_sha256
from app.services.judge_provenance import atomic_write_json


INFRASTRUCTURE_KINDS = {"service", "rate_limit", "auth", "quota", "access_denied", "binary_missing"}


def is_infrastructure_failure(process):
    """Read archived transport status, never a model's explanation or verdict."""
    if process.get("status") != "failed":
        return False
    return (process.get("error_kind") in INFRASTRUCTURE_KINDS
            or str(process.get("error", "")).startswith(
                ("_TransportFailure:", "URLError:", "TimeoutError:")))


def stage_attempt_limits(work, stage, identity, *, session=None, extra_attempts=3,
                         verify_attempt):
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
    allowance = base
    directory = work / "stage-retry-budgets"
    receipts = {}
    for path in sorted(directory.glob(f"{stage}-*.json")):
        receipt = json.loads(path.read_text())
        if (receipt.get("schema") != "artifact-stage-retry/v1"
                or receipt.get("stage") != stage or receipt.get("scope_sha256") != scope
                or not isinstance(receipt.get("session"), str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", receipt["session"])
                or path.name != f"{stage}-{receipt['session']}.json"
                or receipt.get("base_max_attempts") != base
                or type(receipt.get("previous_allowance")) is not int
                or receipt["previous_allowance"] < base
                or type(receipt.get("allowance")) is not int or receipt["allowance"] < base
                or type(receipt.get("extra_attempts")) is not int or receipt["extra_attempts"] < 1):
            raise ValueError("Acquisition retry receipt belongs to different inputs or budget")
        evidence = receipt.get("failed_process")
        if evidence is not None:
            name = evidence["name"]
            if not re.fullmatch(re.escape(stage) + r"-[1-9]\d*", name):
                raise ValueError("Acquisition retry has an invalid attempt")
            verify_attempt(name)
            process_path = work / f"{name}-process.json"
            if (file_sha256(process_path) != evidence["sha256"]
                    or not is_infrastructure_failure(json.loads(process_path.read_text()))):
                raise ValueError("Acquisition recovery failure evidence changed")
        elif receipt["allowance"] != receipt.get("previous_allowance"):
            raise ValueError("Acquisition retry lacks a verified infrastructure failure")
        if receipt["allowance"] != receipt.get("previous_allowance", 0) + (
                receipt["extra_attempts"] if evidence else 0):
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
    failed = None
    if processes and not any(row[3].get("status") == "completed" for row in processes):
        _, name, path, process = max(processes)
        if is_infrastructure_failure(process):
            failed = {"name": name, "sha256": file_sha256(path)}
    receipt = {
        "schema": "artifact-stage-retry/v1", "session": session, "stage": stage,
        "scope_sha256": scope, "base_max_attempts": base, "extra_attempts": extra_attempts,
        "previous_allowance": allowance, "allowance": allowance + (extra_attempts if failed else 0),
        "failed_process": failed,
    }
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write_json(directory / filename, receipt)
    return receipt["allowance"]
