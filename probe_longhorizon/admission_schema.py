from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
ROOT = HERE.parent
BENCHMARKS = ROOT / "benchmarks"
ARTIFACTS = HERE / "artifacts"
ADMISSION_ROOT = ARTIFACTS / "admission"

GATE_PASS = "pass"
GATE_FAIL = "fail"
GATE_WARN = "warn"
GATE_MISSING = "missing"
GATE_STALE = "stale"
GATE_SKIPPED = "skipped"

SUITE_GENERIC_EVAL_READY = "generic_eval_ready"
SUITE_ADMISSION_PENDING = "admission_pending"
SUITE_ADMISSION_BLOCKED = "admission_blocked"
SUITE_ADMITTED_LONGHORIZON = "admitted_longhorizon"
SUITE_STALE = "stale"

LONGHORIZON_REQUIRED_GATES = (
    "lint",
    "golden_replay",
    "flake",
    "mutation",
    "human_review",
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def suite_json_path(suite_id: str) -> Path:
    return BENCHMARKS / suite_id / "suite.json"


def suite_sha1_for_text(raw: str) -> str:
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def suite_sha1(suite_id: str) -> str:
    return suite_sha1_for_text(suite_json_path(suite_id).read_text())


def admission_artifact_dir(suite_id: str) -> Path:
    return ADMISSION_ROOT / suite_id


def load_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def gate_payload(status: str, **kwargs: Any) -> dict[str, Any]:
    payload = {"status": status}
    payload.update(kwargs)
    return payload


def gate_freshness_status(payload: dict[str, Any] | None, current_suite_sha1: str) -> str:
    if not payload:
        return GATE_MISSING
    report_sha1 = payload.get("suite_sha1")
    if not isinstance(report_sha1, str) or not report_sha1.strip():
        return GATE_STALE
    if report_sha1 != current_suite_sha1:
        return GATE_STALE
    return GATE_PASS


def reduce_suite_status(gates: dict[str, dict[str, Any]], required_gates: tuple[str, ...] = LONGHORIZON_REQUIRED_GATES) -> dict[str, Any]:
    missing: list[str] = []
    stale: list[str] = []
    failed: list[str] = []
    warned: list[str] = []

    for gate_name in required_gates:
        gate = gates.get(gate_name) or {"status": GATE_MISSING}
        status = gate.get("status")
        if status == GATE_MISSING or status == GATE_SKIPPED:
            missing.append(gate_name)
        elif status == GATE_STALE:
            stale.append(gate_name)
        elif status == GATE_FAIL:
            failed.append(gate_name)
        elif status == GATE_WARN:
            warned.append(gate_name)

    lint_gate = gates.get("lint") or {}
    generic_eval_ready = lint_gate.get("status") != GATE_FAIL
    longhorizon_ready = not (missing or stale or failed or warned)

    if longhorizon_ready:
        status = SUITE_ADMITTED_LONGHORIZON
    elif stale:
        status = SUITE_STALE
    elif failed:
        status = SUITE_ADMISSION_BLOCKED
    elif generic_eval_ready and (missing or warned):
        status = SUITE_ADMISSION_PENDING
    elif generic_eval_ready:
        status = SUITE_GENERIC_EVAL_READY
    else:
        status = SUITE_ADMISSION_BLOCKED

    return {
        "status": status,
        "generic_eval_ready": generic_eval_ready,
        "longhorizon_ready": longhorizon_ready,
        "blocking_gates": failed,
        "pending_gates": missing + warned,
        "stale_gates": stale,
        "warned_gates": warned,
    }
