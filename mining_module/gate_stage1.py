"""Stage 1 structural checks for mined rubric points."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Mapping

from mining_module import gate_data as gd
from mining_module.gate_common import make_check, make_report, sha256_file

PASS = "PASS"
FAIL = "FAIL"
WARN = "WARN"
INSUFFICIENT = "INSUFFICIENT_DATA"

MAX_EVIDENCE = 50
MAX_VALIDATOR_LINES = 50


def _input_record(path: str | Path) -> dict[str, Any] | None:
    file_path = Path(path)
    if not file_path.exists():
        return None
    try:
        return {"path": str(file_path), "sha256": sha256_file(file_path)}
    except OSError:
        return None


def _provenance_config(cfg: gd.GateConfig) -> dict[str, Any]:
    return {
        "dataset_root": str(cfg.dataset_root),
        "suggestions_path": str(cfg.suggestions_path),
        "validator_path": str(cfg.validator_path) if cfg.validator_path else None,
        "validator_enabled": cfg.validator_enabled,
        "validator_timeout": cfg.validator_timeout,
        "similarity_threshold": cfg.similarity_threshold,
    }


def _decomposition_path(cfg: gd.GateConfig, group: str, task: str) -> Path:
    return cfg.dataset_root / "分工包" / group / "提交" / f"{task}.decomposition.json"


def _load_decomposition_safe(
    path: Path,
) -> tuple[dict[str, Any] | None, str | None]:
    if not path.exists():
        return None, f"decomposition not found: {path}"
    try:
        return gd.load_decomposition(path), None
    except (gd.DataError, OSError) as exc:
        return None, f"cannot read decomposition {path}: {exc}"


def _collect_existing_ids(
    decomposition: dict[str, Any] | None,
) -> tuple[set[str], set[str], set[int], int | None]:
    parent_ids: set[str] = set()
    atom_ids: set[str] = set()
    checkpoints: set[int] = set()
    last_round: int | None = None
    if not isinstance(decomposition, dict):
        return parent_ids, atom_ids, checkpoints, last_round
    rounds = decomposition.get("rounds")
    if not isinstance(rounds, list):
        return parent_ids, atom_ids, checkpoints, last_round
    for index, rnd in enumerate(rounds, 1):
        if not isinstance(rnd, dict):
            continue
        declared = rnd.get("round")
        last_round = declared if isinstance(declared, int) and not isinstance(declared, bool) else index
        checkpoints.add(last_round)
        for bucket in ("parents", "hidden_parents", "mined_parents"):
            values = rnd.get(bucket)
            if not isinstance(values, list):
                continue
            for parent in values:
                if not isinstance(parent, dict):
                    continue
                pid = parent.get("parent_id")
                if pid is not None:
                    parent_ids.add(str(pid))
                atoms = parent.get("atoms")
                if not isinstance(atoms, list):
                    continue
                for atom in atoms:
                    if isinstance(atom, dict) and atom.get("atom_id") is not None:
                        atom_ids.add(str(atom["atom_id"]))
    return parent_ids, atom_ids, checkpoints, last_round


def _check_count(
    parents: list[gd.MinedParent],
    suggestion: gd.SuggestionRow | None,
    suggestion_error: str | None,
) -> dict[str, Any]:
    actual = len(parents)
    suggested = suggestion.suggested if suggestion else None
    metrics = {"actual": actual, "suggested": suggested}
    warnings: list[str] = []
    if suggestion_error:
        warnings.append(suggestion_error)
    elif suggestion is None or suggested is None:
        warnings.append("no suggested count for this task/group; count is diagnostic only")
    elif actual != suggested:
        warnings.append(f"mined parent count {actual} differs from suggested count {suggested}")
    return make_check(
        "S1-1", WARN if warnings else PASS, metrics=metrics, warnings=warnings
    )


def _check_category(parents: list[gd.MinedParent]) -> dict[str, Any]:
    counts = {
        "adversarial": 0,
        "implicit_consistency": 0,
        "regression_break": 0,
        "implicit_common_sense": 0,
    }
    missing = 0
    unknown: list[str] = []
    for parent in parents:
        if parent.category:
            counts[parent.category] += 1
        elif parent.category_raw in (None, ""):
            missing += 1
        else:
            unknown.append(str(parent.category_raw))
    warnings: list[str] = []
    if missing:
        warnings.append(f"{missing}/{len(parents)} parent(s) have no category")
    if unknown:
        warnings.append(f"unrecognized category values: {sorted(set(unknown))}")
    return make_check(
        "S1-2",
        WARN if warnings else PASS,
        metrics={"counts": counts, "total": len(parents), "missing": missing},
        warnings=warnings,
    )


def _read_quote_source(path: Path) -> str | None:
    """Return file text, or None when it cannot be read as text."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _verify_ref(ref: Mapping[str, Any]) -> tuple[bool, str]:
    """Check one would_fail reference against the real file.

    Previously only non-emptiness was checked, so a spec could cite a file that
    does not exist with an invented quote and still pass structure review.
    """
    raw_path = str(ref.get("file") or "").strip()
    quote = str(ref.get("quote") or "").strip()
    if not raw_path or not quote:
        return False, "empty_file_or_quote"
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        return False, "relative_path_not_resolvable"
    if not path.is_file():
        return False, "file_not_found"
    text = _read_quote_source(path)
    if text is None:
        return False, "file_unreadable"
    normalized = " ".join(text.split())
    needle = " ".join(quote.split())
    if needle not in normalized:
        return False, "quote_not_found_in_file"
    return True, "verified"


def _check_would_fail(parents: list[gd.MinedParent]) -> dict[str, Any]:
    missing = [
        {
            "parent_id": parent.parent_id,
            "would_fail_type": type(parent.would_fail_raw).__name__,
        }
        for parent in parents
        if not parent.refs
    ]
    unverifiable_refs: list[dict[str, Any]] = []
    verified_refs = 0
    total_refs = 0
    unverified_parents: list[str] = []
    for parent in parents:
        parent_ok = False
        for ref in parent.refs:
            total_refs += 1
            ok, status = _verify_ref(ref)
            if ok:
                verified_refs += 1
                parent_ok = True
            else:
                unverifiable_refs.append(
                    {
                        "parent_id": parent.parent_id,
                        "file": str(ref.get("file") or ""),
                        "status": status,
                    }
                )
        if parent.refs and not parent_ok:
            unverified_parents.append(parent.parent_id)
    errors: list[str] = []
    if not parents:
        errors.append("no mined parents; would_fail evidence cannot be verified")
    if missing:
        errors.append(
            f"{len(missing)}/{len(parents)} parent(s) lack a non-empty "
            "would_fail file+quote reference"
        )
    if unverified_parents:
        errors.append(
            f"{len(unverified_parents)}/{len(parents)} parent(s) cite evidence that "
            "cannot be verified against the referenced file"
        )
    return make_check(
        "S1-3",
        FAIL if errors else PASS,
        metrics={
            "parents": len(parents),
            "parents_with_refs": len(parents) - len(missing),
            "missing_refs": len(missing),
            "total_refs": total_refs,
            "verified_refs": verified_refs,
            "unverified_refs": len(unverifiable_refs),
            "evidence_verified": not unverified_parents and bool(parents),
            "parents_missing_refs": [item["parent_id"] for item in missing],
            "parents_unverified": unverified_parents,
        },
        evidence=missing + unverifiable_refs[:20],
        errors=errors,
    )


def _check_dedup(
    parents: list[gd.MinedParent], threshold: float
) -> dict[str, Any]:
    duplicate_ids: list[dict[str, str]] = []
    for kind, values in (
        ("parent_id", (parent.parent_id for parent in parents)),
        (
            "atom_id",
            (
                str(atom.get("atom_id") or "")
                for parent in parents
                for atom in parent.atoms
            ),
        ),
    ):
        seen: set[str] = set()
        reported: set[str] = set()
        for value in values:
            if value and value in seen and value not in reported:
                duplicate_ids.append({"kind": kind, "id": value})
                reported.add(value)
            if value:
                seen.add(value)

    prepared = [
        (parent, gd.normalize_text(parent.composite_text()))
        for parent in parents
    ]
    near_duplicates: list[dict[str, Any]] = []
    for index, (left, left_text) in enumerate(prepared):
        if not left_text:
            continue
        for right, right_text in prepared[index + 1 :]:
            if not right_text:
                continue
            ratio = (
                1.0
                if left_text == right_text
                else SequenceMatcher(None, left_text, right_text, autojunk=False).ratio()
            )
            if ratio >= threshold:
                near_duplicates.append(
                    {
                        "left_parent_id": left.parent_id,
                        "right_parent_id": right.parent_id,
                        "similarity": round(ratio, 6),
                    }
                )
    errors = [
        f"exact duplicate {item['kind']} {item['id']!r}" for item in duplicate_ids
    ]
    warnings = [
        f"{len(near_duplicates)} possible near-duplicate parent pair(s) at similarity >= {threshold:.2f}"
    ] if near_duplicates else []
    status = FAIL if errors else (WARN if warnings else PASS)
    return make_check(
        "S1-4",
        status,
        metrics={
            "parents_compared": len(prepared),
            "duplicate_ids": len(duplicate_ids),
            "near_duplicate_pairs": len(near_duplicates),
            "similarity_threshold": threshold,
        },
        evidence=(duplicate_ids + near_duplicates)[:MAX_EVIDENCE],
        errors=errors,
        warnings=warnings,
    )


def _atom_field(atom: dict[str, Any], name: str) -> str:
    value = atom.get(name)
    return value.strip() if isinstance(value, str) else ""


def _check_atom_structure(parents: list[gd.MinedParent]) -> dict[str, Any]:
    errors: list[str] = []
    atom_count = 0
    for parent in parents:
        for atom in parent.atoms:
            atom_count += 1
            aid = str(atom.get("atom_id") or "?")
            for field_name in ("check", "when", "do", "expect"):
                if not _atom_field(atom, field_name):
                    errors.append(f"atom {aid} has empty or missing {field_name}")
            evidence = atom.get("evidence")
            if not isinstance(evidence, list) or not evidence:
                errors.append(f"atom {aid} evidence must be a non-empty array")
            else:
                invalid = [
                    item
                    for item in evidence
                    if not isinstance(item, str) or item not in gd.EVIDENCE_VALUES
                ]
                if invalid:
                    errors.append(f"atom {aid} has invalid evidence values {invalid!r}")
    if not parents:
        errors.append("no mined parents to inspect")
    elif atom_count == 0:
        errors.append("no atoms to inspect")
    return make_check(
        "S1-5",
        FAIL if errors else PASS,
        metrics={"parents": len(parents), "atoms": atom_count},
        errors=errors,
    )


def _check_structure(
    spec: gd.MinedSpec,
    parents: list[gd.MinedParent],
    decomposition: dict[str, Any] | None,
    group: str,
    task: str,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings = list(spec.warnings)
    metrics: dict[str, Any] = {
        "parents": len(parents),
        "atoms": sum(len(parent.atoms) for parent in parents),
        "misplaced": len(spec.misplaced),
    }
    if spec.task_key and str(spec.task_key).strip().upper() != task:
        errors.append(
            f"mined task_key {spec.task_key!r} does not match requested task {task}"
        )
    if spec.group and str(spec.group).strip() != group:
        errors.append(
            f"mined group {spec.group!r} does not match requested group {group}"
        )

    parent_ids, atom_ids, checkpoints, last_round = _collect_existing_ids(decomposition)
    metrics["decomposition_last_round"] = last_round
    metrics["decomposition_checkpoints"] = sorted(checkpoints)
    if decomposition is None:
        warnings.append(
            "task decomposition unavailable; decomposition round and existing-ID "
            "collision checks were skipped"
        )
        if spec.misplaced:
            errors.append(
                f"{len(spec.misplaced)} hidden_implicit parent(s) sit outside "
                "the mined spec last round"
            )
    for parent in parents:
        pid = parent.parent_id
        if parent.source_round is None and last_round is not None:
            parent.source_round = last_round
            if parent.raw.get("origin_checkpoint") is None:
                parent.origin_checkpoint = last_round
            if parent.raw.get("verify_checkpoints") is None:
                parent.verify_checkpoints = [last_round]

        source_round = parent.source_round
        if source_round is not None and last_round is not None:
            if source_round > last_round:
                errors.append(
                    f"parent {pid or '?'} source_round {source_round} is a future "
                    f"checkpoint; last round is {last_round}"
                )
            elif source_round not in checkpoints:
                errors.append(
                    f"parent {pid or '?'} source_round {source_round} is not an "
                    "existing decomposition checkpoint"
                )
            if parent.track == "hidden_implicit" and source_round != last_round:
                errors.append(
                    f"parent {pid or '?'} is hidden_implicit and must be introduced "
                    f"in the last round {last_round}, not {source_round}"
                )

        origin = parent.origin_checkpoint
        if origin is not None and last_round is not None:
            if origin > last_round:
                errors.append(
                    f"parent {pid or '?'} origin_checkpoint {origin} is a future "
                    f"checkpoint; last round is {last_round}"
                )
            elif origin not in checkpoints:
                errors.append(
                    f"parent {pid or '?'} origin_checkpoint {origin} is not an "
                    "existing decomposition checkpoint"
                )

        previous: int | None = None
        seen_checkpoints: set[int] = set()
        for checkpoint in parent.verify_checkpoints:
            if checkpoint in seen_checkpoints:
                errors.append(
                    f"parent {pid or '?'} verify_checkpoints contains duplicate "
                    f"checkpoint {checkpoint}"
                )
            elif previous is not None and checkpoint < previous:
                errors.append(
                    f"parent {pid or '?'} verify_checkpoints must be strictly increasing"
                )
            seen_checkpoints.add(checkpoint)
            previous = checkpoint
            if last_round is not None:
                if checkpoint > last_round:
                    errors.append(
                        f"parent {pid or '?'} verify_checkpoints contains future "
                        f"checkpoint {checkpoint}; last round is {last_round}"
                    )
                elif checkpoint not in checkpoints:
                    errors.append(
                        f"parent {pid or '?'} verify_checkpoints contains unknown "
                        f"checkpoint {checkpoint}"
                    )
            if parent.track == "hidden_implicit" and checkpoint != last_round:
                errors.append(
                    f"parent {pid or '?'} is hidden_implicit; verify_checkpoints "
                    f"may only contain the last round {last_round}, not {checkpoint}"
                )

        if not pid:
            errors.append("parent without parent_id")
        elif pid in parent_ids:
            errors.append(f"parent_id {pid!r} already exists in the decomposition")
        if not parent.atoms:
            errors.append(f"parent {pid or '?'} has no atoms")
        for atom in parent.atoms:
            aid = str(atom.get("atom_id") or "")
            if not aid:
                errors.append(f"parent {pid or '?'} has an atom without atom_id")
            elif aid in atom_ids:
                errors.append(f"atom_id {aid!r} already exists in the decomposition")
            atom_parent = atom.get("parent_id")
            if atom_parent is not None and str(atom_parent) != pid:
                errors.append(
                    f"atom {aid or '?'} parent_id {atom_parent!r} != parent {pid!r}"
                )

    for problem in spec.problems:
        if "would_fail" not in problem and problem not in errors:
            errors.append(problem)
    status = FAIL if errors else (WARN if warnings else PASS)
    return make_check(
        "S1-6", status, metrics=metrics, errors=errors, warnings=warnings
    )


def _run_group_validator(task: str, group: str, cfg: gd.GateConfig) -> dict[str, Any]:
    script = cfg.validator_path
    metrics: dict[str, Any] = {
        "validator_path": str(script) if script else None,
        "enabled": cfg.validator_enabled,
    }
    if not cfg.validator_enabled:
        return make_check(
            "S1-7",
            WARN,
            metrics=metrics,
            warnings=["group validator disabled by config"],
        )
    if script is None or not script.exists():
        return make_check(
            "S1-7",
            WARN,
            metrics=metrics,
            warnings=[f"group validator not found: {script}; external check skipped"],
        )

    manifest_path = cfg.dataset_root / "分工包" / group / "提交" / "提交清单.json"
    metrics.update(
        {"manifest_path": str(manifest_path), "manifest_present": manifest_path.exists()}
    )
    warnings: list[str] = []
    if not manifest_path.exists():
        warnings.append(f"group manifest not found: {manifest_path}; continuing without it")
    else:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            tasks = manifest.get("tasks") if isinstance(manifest, dict) else None
            task_keys = {
                item.get("key") for item in tasks if isinstance(item, dict)
            } if isinstance(tasks, list) else set()
            metrics["task_in_manifest"] = task in task_keys
            if not metrics["task_in_manifest"]:
                warnings.append(f"task {task} is not present in {group} manifest")
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            warnings.append(f"cannot read group manifest {manifest_path}: {exc}")

    command = [
        sys.executable,
        "-B",
        str(script),
        "--root",
        str(cfg.dataset_root),
        "--group",
        group,
        "--task",
        task,
    ]
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    metrics["command"] = command
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=cfg.validator_timeout,
            cwd=str(cfg.dataset_root) if cfg.dataset_root.is_dir() else None,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return make_check(
            "S1-7",
            FAIL,
            metrics=metrics,
            errors=[f"group validator timed out after {cfg.validator_timeout:g}s"],
            warnings=warnings,
        )
    except (OSError, ValueError) as exc:
        return make_check(
            "S1-7",
            FAIL,
            metrics=metrics,
            errors=[f"cannot execute group validator: {exc}"],
            warnings=warnings,
        )

    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    error_lines = [
        line.strip() for line in stdout.splitlines() if line.strip().startswith("ERROR ")
    ]
    warning_lines = [
        line.strip() for line in stdout.splitlines() if line.strip().startswith("WARN ")
    ]
    metrics.update(
        {
            "returncode": completed.returncode,
            "error_count": len(error_lines),
            "warning_count": len(warning_lines),
            "summary": next(
                (line.strip() for line in reversed(stdout.splitlines()) if line.strip()),
                "",
            ),
        }
    )
    errors = error_lines[:MAX_VALIDATOR_LINES]
    if completed.returncode != 0 and not errors:
        errors = [f"group validator exited {completed.returncode}: {stderr.strip()[:1000]}"]
    return make_check(
        "S1-7",
        PASS if completed.returncode == 0 else FAIL,
        metrics=metrics,
        evidence=[
            {
                "returncode": completed.returncode,
                "stdout_tail": stdout[-4000:],
                "stderr_tail": stderr[-2000:],
            }
        ],
        errors=errors,
        warnings=warnings + warning_lines[:MAX_VALIDATOR_LINES],
    )


def _placeholder_checks(reason: str, status: str) -> list[dict[str, Any]]:
    checks = [
        make_check(check_id, status, metrics={"unavailable": True}, errors=[reason])
        for check_id in ("S1-1", "S1-2", "S1-3", "S1-4", "S1-5", "S1-6")
    ]
    checks.append(
        make_check(
            "S1-7",
            WARN,
            metrics={"enabled": False},
            warnings=["group validator not run because mined input is unavailable"],
        )
    )
    return checks


def _aggregate_verdict(checks: Iterable[dict[str, Any]]) -> str:
    statuses = [check["status"] for check in checks]
    if FAIL in statuses:
        return FAIL
    if INSUFFICIENT in statuses:
        return INSUFFICIENT
    return PASS


def run_stage1(
    task: str,
    group: str,
    mined_path: Path,
    config: dict,
) -> dict:
    """Run Stage 1 and return the standard ``gate_common.make_report`` dict."""
    task = str(task).strip().upper()
    group = str(group).strip()
    mined_file = Path(mined_path)
    cfg = gd.GateConfig.from_config(config or {})
    decomposition_path = _decomposition_path(cfg, group, task)

    input_paths = [mined_file, cfg.suggestions_path, decomposition_path]
    if cfg.validator_enabled and cfg.validator_path is not None:
        input_paths.append(cfg.validator_path)
    inputs = [record for path in input_paths if (record := _input_record(path))]
    diagnostics: dict[str, Any] = {
        "dataset_root": str(cfg.dataset_root),
        "suggestions_path": str(cfg.suggestions_path),
        "mined_path": str(mined_file),
    }
    provenance = {
        "inputs": inputs,
        "config": _provenance_config(cfg),
        "replay_only": bool((config or {}).get("replay_only", False)),
    }

    suggestion: gd.SuggestionRow | None = None
    suggestion_error: str | None = None
    try:
        suggestions = gd.load_suggestions(cfg.suggestions_path)
        suggestion = gd.get_suggestion(suggestions, group, task)
        if suggestion is None:
            suggestion_error = f"no suggestion row for {group}/{task}; count is diagnostic only"
        if suggestions.warnings:
            diagnostics["suggestion_warnings"] = suggestions.warnings
    except (OSError, UnicodeDecodeError) as exc:
        suggestion_error = f"cannot read suggestions: {exc}; count is diagnostic only"
    diagnostics["suggested_count"] = suggestion.suggested if suggestion else None

    decomposition, decomposition_error = _load_decomposition_safe(decomposition_path)
    if decomposition_error:
        diagnostics["decomposition_error"] = decomposition_error
    else:
        diagnostics["decomposition_rounds"] = len(decomposition.get("rounds") or [])

    try:
        spec = gd.load_mined_spec(mined_file)
    except FileNotFoundError:
        reason = f"mined submission not found: {mined_file}"
        checks = _placeholder_checks(reason, INSUFFICIENT)
        return make_report(
            "stage1",
            task,
            group,
            INSUFFICIENT,
            checks,
            diagnostics={**diagnostics, "input_error": "mined_file_not_found"},
            provenance=provenance,
        )
    except (gd.DataError, OSError) as exc:
        reason = f"cannot parse mined submission: {exc}"
        checks = _placeholder_checks(reason, FAIL)
        return make_report(
            "stage1",
            task,
            group,
            FAIL,
            checks,
            diagnostics={**diagnostics, "input_error": str(exc)},
            provenance=provenance,
        )

    parents = spec.parents
    diagnostics["mined"] = {
        "schema_version": spec.schema_version,
        "task_key": spec.task_key,
        "group": spec.group,
        "markers_present": spec.markers_present,
        "parent_count": len(parents),
        "atom_count": sum(len(parent.atoms) for parent in parents),
        "warnings": spec.warnings,
        "problems": spec.problems,
    }
    checks = [
        _check_count(parents, suggestion, suggestion_error),
        _check_category(parents),
        _check_would_fail(parents),
        _check_dedup(parents, cfg.similarity_threshold),
        _check_atom_structure(parents),
        _check_structure(spec, parents, decomposition, group, task),
        _run_group_validator(task, group, cfg),
    ]
    diagnostics["mined"]["parents"] = [
        {
            "parent_id": parent.parent_id,
            "source_round": parent.source_round,
            "origin_checkpoint": parent.origin_checkpoint,
            "verify_checkpoints": list(parent.verify_checkpoints),
            "track": parent.track,
        }
        for parent in parents
    ]
    verdict = _aggregate_verdict(checks)
    diagnostics["check_statuses"] = {check["id"]: check["status"] for check in checks}
    return make_report(
        "stage1",
        task,
        group,
        verdict,
        checks,
        diagnostics=diagnostics,
        provenance=provenance,
    )
