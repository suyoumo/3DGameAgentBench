from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "mining-gate/v1"
EXIT_BY_VERDICT = {"PASS": 0, "FAIL": 1, "INSUFFICIENT_DATA": 2}


def sha256_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def canonical_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_check(
    check_id: str,
    status: str,
    *,
    metrics: dict[str, Any] | None = None,
    evidence: list[Any] | None = None,
    errors: list[str] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "status": status,
        "metrics": metrics or {},
        "evidence": evidence or [],
        "errors": errors or [],
        "warnings": warnings or [],
    }


def make_report(
    stage: str,
    task: str,
    group: str,
    verdict: str,
    checks: list[dict[str, Any]],
    *,
    diagnostics: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "stage": stage,
        "task": task,
        "group": group,
        "verdict": verdict,
        "exit_code": EXIT_BY_VERDICT[verdict],
        "checks": checks,
        "diagnostics": diagnostics or {},
        "provenance": provenance or {"inputs": [], "config": {}, "replay_only": False},
    }
