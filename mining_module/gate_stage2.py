"""Stage 2: compare original public parents with mined parents."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from mining_module.gate_common import canonical_hash, make_check, make_report, sha256_file
from mining_module.gate_stats import (
    atom_summary,
    final_band,
    fixed_model_block,
    parent_measurement,
    resolve_setting,
    stats_config,
    weighted_summary,
)

STAGE2_DEFAULTS: dict[str, Any] = {
    "effective_min": 0.60,
    "delta_min": 0.10,
    "sota_models": ["opus5.5", "opus5"],
    "sota_required_below": 2,
    "stretch_max": 0.65,
    "target_max": 0.75,
    "warning_max": 0.80,
    "min_mined_parents": 1,
    "sota_max": 0.75,
    "mined_absolute_max": 0.60,
    "target_mined_count": 10,
    "unverifiable_sensitivity": 0.5,
}

DECOMP_ALIASES = ("decomposition_file", "decomposition_json", "rubric_decomposition")
DATASET_ROOT_ALIASES = ("dataset_dir", "data_root", "repo_root", "dataset")
HARNESS_FIELDS = ("harness", "harness_version", "harness_hash", "harness_sha256", "harness_commit")
SPEC_HASH_FIELDS = (
    "spec_hash",
    "spec_sha256",
    "spec_fingerprint",
    "rubric_hash",
    "rubric_sha256",
    "rubric_spec_hash",
    "decomposition_hash",
    "decomposition_sha256",
)


class Stage2InputError(Exception):
    pass


def _read_json(path: str | Path) -> dict[str, Any]:
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    except FileNotFoundError as exc:
        raise Stage2InputError(f"input_not_found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise Stage2InputError(f"invalid_json: {path}: {exc}") from exc
    except OSError as exc:
        raise Stage2InputError(f"input_unreadable: {path}: {exc}") from exc
    if not isinstance(value, Mapping):
        raise Stage2InputError(f"json_root_not_object: {path}")
    return dict(value)


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _round_number(document: Mapping[str, Any] | None) -> int | None:
    if not document:
        return None
    try:
        return int(document.get("round"))
    except (TypeError, ValueError):
        return None


def _last_round(document: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(document, Mapping):
        return None
    rounds = [item for item in document.get("rounds") or [] if isinstance(item, Mapping)]
    if not rounds:
        return None
    return dict(max(rounds, key=lambda item: _round_number(item) or 0))


def _parent_id(parent: Mapping[str, Any]) -> str:
    value = parent.get("parent_id", parent.get("id", ""))
    return str(value).strip()


def _unique_parents(entries: Iterable[Any]) -> list[Mapping[str, Any]]:
    result: dict[str, Mapping[str, Any]] = {}
    for entry in entries:
        if isinstance(entry, Mapping) and _parent_id(entry):
            result.setdefault(_parent_id(entry), entry)
    return list(result.values())


def _public_specs(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    last = _last_round(document)
    return _unique_parents((last or {}).get("parents") or [])


def _mined_specs(document: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    if document is None:
        return []
    container: Mapping[str, Any] = _last_round(document) or document
    entries: list[Any] = []
    for key in ("mined_parents", "parents", "hidden_parents"):
        entries.extend(container.get(key) or [])
    return _unique_parents(entries)


def _verify_checkpoints(parent: Mapping[str, Any], final_round: int | None) -> list[int]:
    source_round = final_round
    for key in ("source_round", "origin_checkpoint", "round"):
        try:
            source_round = int(parent[key])
            break
        except (KeyError, TypeError, ValueError):
            continue
    raw = parent.get("verify_checkpoints")
    values = raw if isinstance(raw, (list, tuple)) else [raw] if raw is not None else [source_round]
    checkpoints = []
    for value in values:
        try:
            checkpoint = int(value)
        except (TypeError, ValueError):
            continue
        if checkpoint not in checkpoints:
            checkpoints.append(checkpoint)
    return sorted(checkpoints)


def _mined_applies_to_round(
    parent: Mapping[str, Any], round_number: int | None, final_round: int | None
) -> bool:
    track = str(parent.get("track", parent.get("mined_track", "hidden_implicit"))).strip().lower()
    if track != "public_sharpened":
        return round_number == final_round
    return round_number in _verify_checkpoints(parent, final_round)


def _decomposition_weights(document: Mapping[str, Any]) -> dict[str, Any]:
    last = _last_round(document) or {}
    weights: dict[str, Any] = {}
    for key in ("parents", "hidden_parents"):
        for parent in _unique_parents(last.get(key) or []):
            weights[_parent_id(parent)] = parent.get("weight", 1.0)
    return weights


def _model_entries(last: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]]:
    models = (last or {}).get("models")
    if not isinstance(models, Mapping):
        return {}
    return {str(model): entry for model, entry in models.items() if isinstance(entry, Mapping)}


def _is_scored(entry: Mapping[str, Any]) -> bool:
    status = entry.get("round_status")
    if status is not None:
        return str(status).strip().lower() == "scored"
    return bool(entry.get("parents"))


def _score_parents(entry: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {_parent_id(parent): parent for parent in _unique_parents(entry.get("parents") or [])}


def _normalise_filename(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text or None


def _find_decomposition(
    score_path: Path,
    score_doc: Mapping[str, Any],
    task: str,
    group: str,
    config: Mapping[str, Any],
) -> Path | None:
    candidates: list[Path] = []
    explicit = resolve_setting(config, "decomposition_path", None, aliases=DECOMP_ALIASES)
    if explicit:
        candidates.append(Path(str(explicit)))
    declared = _normalise_filename(score_doc.get("decomposition_file"))
    dataset_root = resolve_setting(config, "dataset_root", None, aliases=DATASET_ROOT_ALIASES)
    if declared:
        relative = Path(declared)
        if relative.is_absolute():
            candidates.append(relative)
        else:
            candidates.extend((score_path.parent.parent / relative, score_path.parent / relative))
            if dataset_root:
                candidates.extend(
                    (Path(str(dataset_root)) / relative, Path(str(dataset_root)) / "分工包" / group / relative)
                )
    candidates.extend(
        (
            score_path.with_name(f"{task}.decomposition.json"),
            score_path.parent.parent / "提交" / f"{task}.decomposition.json",
        )
    )
    if dataset_root:
        root = Path(str(dataset_root))
        candidates.extend(
            (
                root / "分工包" / group / "提交" / f"{task}.decomposition.json",
                root / "分工包" / group / f"{task}.decomposition.json",
            )
        )
    for candidate in dict.fromkeys(candidates):
        if candidate.is_file():
            return candidate
    return None


def _joined_records(
    specs: Sequence[Mapping[str, Any]],
    scored: Mapping[str, Mapping[str, Any]],
    fallback_weights: Mapping[str, Any],
    config: Mapping[str, Any],
) -> list[dict[str, Any]]:
    records = []
    for spec in specs:
        parent_id = _parent_id(spec)
        score_parent = scored.get(parent_id, {"parent_id": parent_id, "atoms": []})
        weight = spec.get("weight", fallback_weights.get(parent_id, config["default_parent_weight"]))
        records.append(
            parent_measurement(
                score_parent,
                weight,
                unverifiable_sensitivity=config["unverifiable_sensitivity"],
                default_weight=config["default_parent_weight"],
            )
        )
    return records


def _delta(public: Mapping[str, Any], mined: Mapping[str, Any]) -> float | None:
    if public.get("average") is None or mined.get("average") is None:
        return None
    return float(public["average"]) - float(mined["average"])


def _sensitivity(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    renamed = [dict(record, score=record.get("sensitivity_score")) for record in records]
    return weighted_summary(renamed)


def _metadata(document: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    containers = [document]
    last = _last_round(document)
    if last:
        containers.append(last)
    for container in containers:
        for field in HARNESS_FIELDS + SPEC_HASH_FIELDS:
            value = container.get(field)
            if isinstance(value, (str, int, float, bool)):
                result[field] = value
    return result


def _public_fingerprint(
    entries: Mapping[str, Mapping[str, Any]], public_ids: set[str]
) -> dict[str, Any]:
    by_model: dict[str, str] = {}
    for model, entry in entries.items():
        items = []
        for parent in _unique_parents(entry.get("parents") or []):
            if _parent_id(parent) not in public_ids:
                continue
            atoms = [
                {
                    "atom_id": atom.get("atom_id", atom.get("id")),
                    "check": atom.get("check"),
                    "when": atom.get("when"),
                    "do": atom.get("do"),
                    "expect": atom.get("expect"),
                }
                for atom in parent.get("atoms") or []
                if isinstance(atom, Mapping)
            ]
            atoms.sort(key=lambda atom: str(atom["atom_id"]))
            items.append(
                {
                    "parent_id": _parent_id(parent),
                    "parent_name": parent.get("parent_name"),
                    "parent_text": parent.get("parent_text"),
                    "atoms": atoms,
                }
            )
        items.sort(key=lambda parent: parent["parent_id"])
        if items:
            by_model[model] = canonical_hash(items)
    return {"by_model": by_model, "available": bool(by_model)}


def _consistency(
    current_doc: Mapping[str, Any],
    history_doc: Mapping[str, Any] | None,
    current_last: Mapping[str, Any],
    history_last: Mapping[str, Any] | None,
    current_models: Sequence[str],
    history_models: Sequence[str],
    public_ids: set[str],
) -> dict[str, Any]:
    if history_doc is None:
        return {
            "status": "PASS",
            "history_provided": False,
            "mismatches": [],
            "unavailable": ["history"],
            "compared": {},
        }

    mismatches: list[dict[str, Any]] = []
    unavailable: list[str] = []
    compared: dict[str, Any] = {
        "models": {"current": list(current_models), "history": list(history_models)}
    }
    if set(current_models) != set(history_models):
        mismatches.append({"field": "models", **compared["models"]})

    current_file = _normalise_filename(current_doc.get("decomposition_file"))
    history_file = _normalise_filename(history_doc.get("decomposition_file"))
    compared["decomposition_file"] = {"current": current_file, "history": history_file}
    if current_file and history_file:
        if current_file != history_file:
            mismatches.append({"field": "decomposition_file", "current": current_file, "history": history_file})
    else:
        unavailable.append("decomposition_file")

    current_fp = _public_fingerprint(_model_entries(current_last), public_ids)
    history_fp = _public_fingerprint(_model_entries(history_last), public_ids)
    compared["public_parent_atom_fingerprint"] = {
        "current": current_fp["by_model"],
        "history": history_fp["by_model"],
    }
    common_models = sorted(set(current_fp["by_model"]) & set(history_fp["by_model"]))
    for model in common_models:
        if current_fp["by_model"][model] != history_fp["by_model"][model]:
            mismatches.append(
                {
                    "field": "public_parent_atom_fingerprint",
                    "model": model,
                    "current": current_fp["by_model"][model],
                    "history": history_fp["by_model"][model],
                }
            )
    if not common_models:
        unavailable.append("public_parent_atom_fingerprint")

    current_meta = _metadata(current_doc)
    history_meta = _metadata(history_doc)
    compared["hashes"] = {"current": current_meta, "history": history_meta}
    for field in HARNESS_FIELDS + SPEC_HASH_FIELDS:
        if field in current_meta and field in history_meta:
            if str(current_meta[field]) != str(history_meta[field]):
                mismatches.append(
                    {"field": field, "current": current_meta[field], "history": history_meta[field]}
                )
        elif field in current_meta or field in history_meta:
            unavailable.append(field)
    if not any(field in current_meta and field in history_meta for field in HARNESS_FIELDS):
        unavailable.append("harness_hash")
    if not any(field in current_meta and field in history_meta for field in SPEC_HASH_FIELDS):
        unavailable.append("spec_hash")

    return {
        "status": "FAIL" if mismatches else "PASS",
        "history_provided": True,
        "mismatches": mismatches,
        "unavailable": sorted(set(unavailable)),
        "compared": compared,
    }


def _provenance(
    paths: Iterable[tuple[str, Path | None]],
    config: Mapping[str, Any],
    replay_only: bool = False,
) -> dict[str, Any]:
    inputs = []
    for role, path in paths:
        if path is None:
            continue
        item: dict[str, Any] = {"role": role, "path": str(path)}
        try:
            item["sha256"] = sha256_file(path)
        except OSError:
            item["sha256"] = None
        inputs.append(item)
    return {"inputs": inputs, "config": stats_config(config), "replay_only": replay_only}


def _is_replay_only(*documents: Mapping[str, Any] | None) -> bool:
    """A proxy/replay artifact must never produce a production verdict.

    The flag is read from every input document; previously it was hardcoded
    False so a replay payload silently graded as if it were a real run.
    """
    for document in documents:
        if not isinstance(document, Mapping):
            continue
        for key in ("replay_only", "proxy_only", "is_replay"):
            if document.get(key) is True:
                return True
        acceptance = document.get("production_acceptance")
        if acceptance is False:
            return True
        source = str(document.get("source") or document.get("mode") or "").strip().lower()
        if source in {"replay", "proxy", "replay_only"}:
            return True
    return False


def _run_stage2(
    task: str,
    group: str,
    score_path: Path,
    history_path: Path | None,
    mined_path: Path | None,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    cfg = stats_config(config)
    current_doc = _read_json(score_path)
    history_doc = _read_json(history_path) if history_path else None
    current_last = _last_round(current_doc)
    history_last = _last_round(history_doc)
    current_entries = _model_entries(current_last)
    current_models = sorted(model for model, entry in current_entries.items() if _is_scored(entry))
    history_entries = _model_entries(history_last)
    history_models = sorted(model for model, entry in history_entries.items() if _is_scored(entry))
    if not current_models:
        raise Stage2InputError("score_current_has_no_scored_models")

    decomposition_path = _find_decomposition(score_path, current_doc, task, group, config)
    if decomposition_path is None:
        raise Stage2InputError("decomposition_not_found")
    decomposition_doc = _read_json(decomposition_path)
    public_specs = _public_specs(decomposition_doc)
    if not public_specs:
        raise Stage2InputError("decomposition_has_no_public_parents")
    decomposition_last = _last_round(decomposition_doc)
    hidden_specs = _unique_parents((decomposition_last or {}).get("hidden_parents") or [])
    decomposition_rounds = [
        item for item in decomposition_doc.get("rounds") or [] if isinstance(item, Mapping)
    ]
    final_round = _round_number(decomposition_last)
    score_rounds = {
        _round_number(item): item
        for item in current_doc.get("rounds") or []
        if isinstance(item, Mapping) and _round_number(item) is not None
    }
    mined_doc = _read_json(mined_path) if mined_path else None
    mined_specs = _mined_specs(mined_doc)
    final_mined_specs = [
        parent for parent in mined_specs if _mined_applies_to_round(parent, final_round, final_round)
    ]
    fallback_weights = _decomposition_weights(decomposition_doc)

    models: dict[str, Any] = {}
    all_public: list[dict[str, Any]] = []
    all_merged: list[dict[str, Any]] = []
    all_mined: list[dict[str, Any]] = []
    for model in current_models:
        scored = _score_parents(current_entries[model])
        public_records = _joined_records(public_specs, scored, fallback_weights, cfg)
        merged_records = _joined_records(
            [*public_specs, *hidden_specs, *final_mined_specs], scored, fallback_weights, cfg
        )
        mined_records = _joined_records(final_mined_specs, scored, fallback_weights, cfg)
        public = weighted_summary(public_records)
        merged = weighted_summary(merged_records)
        mined = weighted_summary(mined_records)
        public_sensitivity = _sensitivity(public_records)
        mined_sensitivity = _sensitivity(mined_records)
        round_scores = []
        public_round_averages = []
        merged_round_averages = []
        public_round_rates = []
        trajectory_complete = True
        overall_complete = True
        for decomposition_round in decomposition_rounds:
            round_number = _round_number(decomposition_round)
            score_round = score_rounds.get(round_number)
            entry = _model_entries(score_round).get(model)
            round_scored = entry is not None and _is_scored(entry)
            trajectory_complete = trajectory_complete and round_scored
            round_scored_parents = _score_parents(entry or {})
            round_public_specs = _unique_parents(decomposition_round.get("parents") or [])
            round_hidden_specs = _unique_parents(decomposition_round.get("hidden_parents") or [])
            round_public_records = _joined_records(
                round_public_specs, round_scored_parents, fallback_weights, cfg
            )
            round_mined_specs = [
                parent
                for parent in mined_specs
                if _mined_applies_to_round(parent, round_number, final_round)
            ]
            round_merged_specs = [*round_public_specs, *round_hidden_specs, *round_mined_specs]
            round_merged_records = _joined_records(
                round_merged_specs, round_scored_parents, fallback_weights, cfg
            )
            round_public = weighted_summary(round_public_records)
            round_merged = weighted_summary(round_merged_records)
            public_round_averages.append(round_public["average"])
            merged_round_averages.append(round_merged["average"])
            public_round_rates.append(round_public["effective_rate"])
            overall_complete = (
                overall_complete and round_scored and round_merged["average"] is not None
            )
            round_scores.append(
                {
                    "round": round_number,
                    "scored": round_scored,
                    "public_round_score": round_public["average"],
                    "merged_round_score": round_merged["average"],
                    "public_effective_rate": round_public["effective_rate"],
                    "merged_effective_rate": round_merged["effective_rate"],
                    "mined_parent_ids": [_parent_id(parent) for parent in round_mined_specs],
                    "public": round_public,
                    "merged": round_merged,
                }
            )
        public_overall_complete = trajectory_complete and all(
            value is not None for value in public_round_averages
        )
        public_overall = (
            sum(public_round_averages) / len(public_round_averages)
            if public_overall_complete and public_round_averages
            else None
        )
        overall = (
            sum(merged_round_averages) / len(merged_round_averages)
            if overall_complete and merged_round_averages
            else None
        )
        public_overall_effective_rate = (
            sum(public_round_rates) / len(public_round_rates)
            if trajectory_complete
            and public_round_rates
            and all(rate is not None for rate in public_round_rates)
            else None
        )
        overall_delta = (
            public_overall - overall if public_overall is not None and overall is not None else None
        )
        final_scores = round_scores[-1] if round_scores else {}
        public_final_score = final_scores.get("public_round_score")
        merged_final_score = final_scores.get("merged_round_score")
        final_delta = (
            public_final_score - merged_final_score
            if public_final_score is not None and merged_final_score is not None
            else None
        )
        models[model] = {
            "public": public,
            "merged": merged,
            "mined": mined,
            "mined_score": mined["average"],
            "delta": _delta(public, mined),
            "round_scores": round_scores,
            "trajectory_complete": trajectory_complete,
            "public_overall_complete": public_overall_complete,
            "overall_complete": overall_complete,
            "public_overall_effective_rate": public_overall_effective_rate,
            "public_overall": public_overall,
            "overall": overall,
            "overall_score": overall,
            "overall_delta": overall_delta,
            "public_final_score": public_final_score,
            "merged_final_score": merged_final_score,
            "final_delta": final_delta,
            "public_atoms": atom_summary(public_records),
            "merged_atoms": atom_summary(merged_records),
            "mined_atoms": atom_summary(mined_records),
            "sensitivity": {
                "public_average": public_sensitivity["average"],
                "mined_average": mined_sensitivity["average"],
                "delta": _delta(public_sensitivity, mined_sensitivity),
            },
            "public_parents": public_records,
            "merged_parents": merged_records,
            "mined_parents": mined_records,
        }
        all_public.extend(public_records)
        all_merged.extend(merged_records)
        all_mined.extend(mined_records)

    public = weighted_summary(all_public)
    merged = weighted_summary(all_merged)
    mined = weighted_summary(all_mined)
    public_sensitivity = _sensitivity(all_public)
    mined_sensitivity = _sensitivity(all_mined)
    delta = _delta(public, mined)
    sensitivity_delta = _delta(public_sensitivity, mined_sensitivity)
    # SOTA 参照必须是固定模型组，不能由被测分数反过来选裁判：
    # 加 mined 点会改变 overall，若按 overall 取最大值，SOTA 模型本身会漂移，
    # 导致 overall_delta 的分子分母同时换人、跨题跨轮不可比。
    sota_block = fixed_model_block(models, cfg["sota_models"])
    sota_model = ",".join(sota_block["used"]) if sota_block["used"] else None
    sota_score = sota_block["overall"]
    public_overall = sota_block["public_overall"]
    overall_delta = sota_block["overall_delta"]
    sota_final_score = sota_block["merged_final_score"]
    sota_public_final = sota_block["public_final_score"]
    final_delta = sota_block["final_delta"]
    band = final_band(
        sota_block["per_model_final"],
        required_below=cfg["sota_required_below"],
        stretch_max=cfg["stretch_max"],
        target_max=cfg["target_max"],
        warning_max=cfg["warning_max"],
    )
    band_status = band["band"]
    band_reason = band["reason"]
    # 末轮基线：只要 SOTA 模型组末轮有主分即可，不要求整条 overall 轨迹完整
    final_baseline_available = bool(
        sota_block["used"]
        and sota_block["final_public_effective_rate"] is not None
        and sota_block["final_public_effective_rate"] + 1e-12 >= cfg["effective_min"]
    )
    mined_count = len(mined_specs)
    # 逐轮轨迹的“代表模型”：SOTA 模型组的第一个可用模型。
    # 验收按逐模型末轮分计数，逐轮明细只用于解释降分来源。
    trace_model = sota_block["used"][0] if sota_block["used"] else None
    affected_rounds = []
    for round_score in models[trace_model]["round_scores"] if trace_model else []:
        public_round_score = round_score["public_round_score"]
        merged_round_score = round_score["merged_round_score"]
        if public_round_score is None or merged_round_score is None:
            continue
        round_drop = public_round_score - merged_round_score
        if round_drop > 1e-12:
            affected_rounds.append(
                {
                    "round": round_score["round"],
                    "public_round_score": public_round_score,
                    "merged_round_score": merged_round_score,
                    "drop": round_drop,
                }
            )
    rounds_with_drop = len(affected_rounds)
    regression_pairs = []
    sota_rounds = {
        item["round"]: item for item in models[trace_model]["round_scores"]
    } if trace_model else {}
    for parent in mined_specs:
        checkpoints = _verify_checkpoints(parent, final_round)
        for from_round, to_round in zip(checkpoints, checkpoints[1:]):
            if not (
                _mined_applies_to_round(parent, from_round, final_round)
                and _mined_applies_to_round(parent, to_round, final_round)
            ):
                continue
            from_scores = sota_rounds.get(from_round)
            to_scores = sota_rounds.get(to_round)
            if not from_scores or not to_scores:
                continue
            from_score = from_scores["public_round_score"]
            to_score = to_scores["merged_round_score"]
            if from_score is None or to_score is None:
                continue
            regression_pairs.append(
                {
                    "parent_id": _parent_id(parent),
                    "from": from_round,
                    "to": to_round,
                    "from_score": from_score,
                    "to_score": to_score,
                    "drop": from_score - to_score,
                }
            )
    multi_round_regression = rounds_with_drop >= 2 and any(
        pair["drop"] > 1e-12 for pair in regression_pairs
    )
    mined_effective_enough = (
        mined["effective_rate"] is not None
        and mined["effective_rate"] + 1e-12 >= cfg["effective_min"]
    )
    mining_effective = bool(
        overall_delta is not None
        and overall_delta + 1e-12 >= cfg["delta_min"]
        and mined_effective_enough
    )
    # 诊断量：只挖末轮时 overall_delta 恒等于 final_delta / N，
    # 因此它的物理上限就是 SOTA 末轮 public 分除以轮数。
    sota_round_total = len(models[sota_block["used"][0]]["round_scores"]) if sota_block["used"] else None
    overall_delta_ceiling = (
        sota_public_final / sota_round_total
        if sota_public_final is not None and sota_round_total
        else None
    )
    # 诊断锚：old-style 判定，保留给报告对照，不参与 verdict
    difficulty_target_reached = bool(
        sota_score is not None and sota_score <= cfg["sota_max"] + 1e-12
    )
    final_round_target_reached = band_status in {"STRETCH", "TARGET", "WARNING"}

    reasons: list[str] = []
    if mined_path is None:
        reasons.append("mined_spec_not_provided")
    elif not mined_specs:
        reasons.append("mined_spec_has_no_valid_parent_id")
    for name, summary in (("public", public), ("mined", mined)):
        if summary["average"] is None:
            reasons.append(f"no_valid_{name}_parent")
        rate = summary["effective_rate"]
        if rate is None:
            reasons.append(f"{name}_effective_rate_unavailable")
        elif rate < cfg["effective_min"]:
            reasons.append(f"{name}_effective_rate_below_threshold")
    effective_status = "PASS" if not reasons else "INSUFFICIENT_DATA"
    consistency = _consistency(
        current_doc,
        history_doc,
        current_last,
        history_last,
        current_models,
        history_models,
        {_parent_id(parent) for parent in public_specs},
    )

    acceptance_scope = "final_round" if final_baseline_available else "mined_absolute_fallback"
    sota_band_verified = final_baseline_available
    overall_delta_verified = bool(sota_block["overall_used"])
    replay_input = _is_replay_only(current_doc, history_doc, mined_doc, decomposition_doc)
    reason = None
    next_action = None
    warnings: list[str] = []
    decision_errors: list[str] = []
    final_round_missing = _round_number(current_last) != _round_number(decomposition_last)
    mined_insufficient_reason = None
    if mined_path is None:
        mined_insufficient_reason = "mined_spec_not_provided"
    elif not mined_specs:
        mined_insufficient_reason = "mined_spec_has_no_valid_parent_id"
    elif mined["average"] is None:
        mined_insufficient_reason = "no_valid_mined"
    elif not mined_effective_enough:
        mined_insufficient_reason = "mined_effective_rate_below_threshold"
    elif mined_count < cfg["min_mined_parents"]:
        # 覆盖要求：每道题都必须真的挖过，不能靠“本来就够难”免检
        mined_insufficient_reason = "mined_coverage_below_minimum"
    if final_round_missing:
        decision_status = "INSUFFICIENT_DATA"
        reason = "final_round_missing"
        decision_errors = ["final_round_missing"]
    elif mined_insufficient_reason:
        decision_status = "INSUFFICIENT_DATA"
        reason = mined_insufficient_reason
        decision_errors = [mined_insufficient_reason]
    elif not sota_block["used"]:
        decision_status = "INSUFFICIENT_DATA"
        reason = "sota_models_unavailable"
        decision_errors = ["sota_models_unavailable"]
    elif band_status == "UNMEASURED":
        decision_status = "INSUFFICIENT_DATA"
        sota_band_verified = False
        reason = band_reason
        decision_errors = [reason]
    elif not final_baseline_available:
        # public 无法形成完整 overall 时只能做 mined-only 回退
        sota_band_verified = False
        overall_delta_verified = False
        if mined["average"] < cfg["mined_absolute_max"]:
            decision_status = "PASS"
        else:
            decision_status = "FAIL"
            reason = "mined_absolute_too_high"
            decision_errors.append("mined_absolute_at_or_above_threshold")
    else:
        # 主锚：固定 SOTA 模型组在最后一轮的 merged 分数落在难度带内。
        # overall 受轮数稀释（只挖末轮时 overall_delta = final_delta / N），
        # N>=11 时理论上不可能到 0.10，因此 overall 只作诊断，不参与判定。
        if band_status in {"STRETCH", "TARGET"}:
            decision_status = "PASS"
            reason = band_reason
        elif band_status == "WARNING":
            # 超过目标但落在容忍带内：通过，但必须带 warning 标记
            decision_status = "PASS"
            reason = band_reason
            warnings.append(
                f"最低 {cfg['sota_required_below']} 个 SOTA 模型未到 {cfg['stretch_max']:.2f}"
                f"；全部 <= {cfg['warning_max']:.2f} 但超过目标 {cfg['target_max']:.2f}"
            )
        else:
            decision_status = "FAIL"
            reason = band_reason
            decision_errors.append(band_reason)
            if mined_count < cfg["target_mined_count"]:
                next_action = "add_mined_to_10_and_rescore"
    if consistency["mismatches"]:
        verdict = "FAIL"
        reason = "history_inconsistent"
        next_action = None
    elif replay_input:
        # 代理/回放产物只能用于演示，不得产生生产裁决（文档第 11 节）
        verdict = "INSUFFICIENT_DATA"
        decision_status = "INSUFFICIENT_DATA"
        reason = "replay_only_input"
        next_action = "rerun_with_production_score"
        decision_errors.append("replay_only_input")
    else:
        verdict = decision_status

    anchor_metrics = {
        "delta_min": cfg["delta_min"],
        "sota_max": cfg["sota_max"],
        "mined_absolute_max": cfg["mined_absolute_max"],
        "target_mined_count": cfg["target_mined_count"],
        "public_average": public["average"],
        "merged_average": merged["average"],
        "mined_average": mined["average"],
        "mined_score": mined["average"],
        "delta": delta,
        # ---- 主锚：固定 SOTA 模型组的末轮难度带 ----
        "sota_models_requested": sota_block["requested"],
        "sota_models_used": sota_block["used"],
        "sota_models_missing": sota_block["missing"],
        "sota_models_incomplete": sota_block["incomplete"],
        "sota_model_set": sota_model,
        "sota_final_score": sota_final_score,
        "sota_public_final": sota_public_final,
        "final_delta": final_delta,
        "stretch_max": cfg["stretch_max"],
        "target_max": cfg["target_max"],
        "warning_max": cfg["warning_max"],
        "sota_required_below": cfg["sota_required_below"],
        "below_stretch": band["below_stretch"],
        "below_stretch_count": band["below_stretch_count"],
        "above_target": band["above_target"],
        "above_warning": band["above_warning"],
        "sota_final_max": band["max_score"],
        "sota_final_min": band["min_score"],
        "final_band": band_status,
        "final_round_target_reached": final_round_target_reached,
        "min_mined_parents": cfg["min_mined_parents"],
        "public_final_effective_rate": sota_block["final_public_effective_rate"],
        "sota_per_model": sota_block["per_model"],
        "sota_per_model_final": band["per_model"],
        # ---- 诊断：overall 不参与判定 ----
        "public_overall": public_overall,
        "overall": sota_score,
        "overall_score": sota_score,
        "sota_model": sota_model,
        "sota_score": sota_score,
        "overall_delta": overall_delta,
        "overall_delta_ceiling": overall_delta_ceiling,
        "round_total": sota_round_total,
        "public_final_score": sota_public_final,
        "merged_final_score": sota_final_score,
        "mining_effective": mining_effective,
        "difficulty_target_reached": difficulty_target_reached,
        "affected_rounds": affected_rounds,
        "regression_pairs": regression_pairs,
        "rounds_with_drop": rounds_with_drop,
        "multi_round_regression": multi_round_regression,
        "mined_count": mined_count,
        "final_baseline_available": final_baseline_available,
        "acceptance_scope": acceptance_scope,
        "sota_band_verified": sota_band_verified,
        "overall_delta_verified": overall_delta_verified,
        "reason": reason,
        "next_action": next_action,
        "models": {
            model: {
                "public_average": data["public"]["average"],
                "merged_average": data["merged"]["average"],
                "mined_average": data["mined"]["average"],
                "delta": data["delta"],
                "round_scores": data["round_scores"],
                "public_overall": data["public_overall"],
                "overall": data["overall"],
                "overall_score": data["overall_score"],
                "overall_delta": data["overall_delta"],
                "public_final_score": data["public_final_score"],
                "merged_final_score": data["merged_final_score"],
                "final_delta": data["final_delta"],
                "overall_complete": data["overall_complete"],
                "public_overall_effective_rate": data["public_overall_effective_rate"],
                "mined_score": data["mined_score"],
            }
            for model, data in models.items()
        },
    }
    s2_1 = make_check(
        "S2-1",
        effective_status,
        metrics={
            "effective_min": cfg["effective_min"],
            "public": public,
            "merged": merged,
            "mined": mined,
            "public_atoms": atom_summary(all_public),
            "merged_atoms": atom_summary(all_merged),
            "mined_atoms": atom_summary(all_mined),
        },
        evidence=[f"last_round={_round_number(current_last)}; models={current_models}"],
        errors=reasons,
        warnings=["effective_rate=measured_parent_weight/declared_parent_weight"],
    )
    s2_2 = make_check(
        "S2-2",
        decision_status,
        metrics=anchor_metrics,
        evidence=[
            "primary anchor: count of FIXED sota_models whose own merged_final_score<=stretch_max",
            "PASS(STRETCH) when below_stretch_count>=sota_required_below",
            "PASS(TARGET) when no model exceeds target_max; PASS(WARNING) when none exceeds warning_max; else FAIL",
            "final_delta=sota_public_final-sota_final_score over the same fixed model set",
            "overall_score=equal-weight mean of complete per-round merged scores (diagnostic only)",
            "overall_delta_ceiling=public_final_score/round_total bounds any last-round-only overall_delta",
        ],
        errors=decision_errors,
        warnings=warnings,
    )
    s2_3 = make_check(
        "S2-3",
        "PASS" if sensitivity_delta is not None else "INSUFFICIENT_DATA",
        metrics={
            "auxiliary_only": True,
            "unverifiable_sensitivity": cfg["unverifiable_sensitivity"],
            "public_average": public_sensitivity["average"],
            "mined_average": mined_sensitivity["average"],
            "delta": sensitivity_delta,
            "models": {model: data["sensitivity"] for model, data in models.items()},
        },
        evidence=["Strict parent UNVERIFIABLE is counted at the configured value; MISSING remains unmeasured"],
    )
    s2_4 = make_check(
        "S2-4",
        consistency["status"],
        metrics={
            "history_provided": consistency["history_provided"],
            "mismatch_count": len(consistency["mismatches"]),
            "mismatches": consistency["mismatches"],
            "unavailable_fields": consistency["unavailable"],
            "compared": consistency["compared"],
        },
        errors=[f"mismatch:{item['field']}" for item in consistency["mismatches"]],
        warnings=[] if history_doc is not None else ["score_history_not_provided"],
    )

    diagnostics = {
        "last_round": _round_number(current_last),
        "models": models,
        "summary": {
            "public": public,
            "merged": merged,
            "mined": mined,
            "mined_score": mined["average"],
            "delta": delta,
            "sota_models_requested": sota_block["requested"],
            "sota_models_used": sota_block["used"],
            "sota_models_missing": sota_block["missing"],
            "sota_model": sota_model,
            "sota_final_score": sota_final_score,
            "sota_public_final": sota_public_final,
            "stretch_max": cfg["stretch_max"],
            "target_max": cfg["target_max"],
            "warning_max": cfg["warning_max"],
            "sota_required_below": cfg["sota_required_below"],
            "below_stretch": band["below_stretch"],
            "below_stretch_count": band["below_stretch_count"],
            "above_target": band["above_target"],
            "above_warning": band["above_warning"],
            "sota_per_model_final": band["per_model"],
            "sota_final_max": band["max_score"],
            "sota_final_min": band["min_score"],
            "min_mined_parents": cfg["min_mined_parents"],
            "final_band": band_status,
            "final_round_target_reached": final_round_target_reached,
            "public_overall": public_overall,
            "overall": sota_score,
            "overall_score": sota_score,
            "sota_score": sota_score,
            "overall_delta": overall_delta,
            "overall_delta_ceiling": overall_delta_ceiling,
            "round_total": sota_round_total,
            "public_final_score": sota_public_final,
            "merged_final_score": sota_final_score,
            "final_delta": final_delta,
            "mining_effective": mining_effective,
            "difficulty_target_reached": difficulty_target_reached,
            "affected_rounds": affected_rounds,
            "regression_pairs": regression_pairs,
            "rounds_with_drop": rounds_with_drop,
            "multi_round_regression": multi_round_regression,
            "mined_count": mined_count,
            "target_mined_count": cfg["target_mined_count"],
            "acceptance_scope": acceptance_scope,
            "reason": reason,
            "next_action": next_action,
            "public_atoms": atom_summary(all_public),
            "merged_atoms": atom_summary(all_merged),
            "mined_atoms": atom_summary(all_mined),
        },
        "main_anchor": {
            "status": decision_status,
            **anchor_metrics,
            "pass": decision_status == "PASS",
        },
        "sensitivity": {
            "auxiliary_only": True,
            "unverifiable_sensitivity": cfg["unverifiable_sensitivity"],
            "public_average": public_sensitivity["average"],
            "mined_average": mined_sensitivity["average"],
            "delta": sensitivity_delta,
        },
        "consistency": consistency,
        "decomposition_path": str(decomposition_path),
        "mined_spec_path": str(mined_path) if mined_path else None,
        "public_parent_ids": [_parent_id(parent) for parent in public_specs],
        "mined_parent_ids": [_parent_id(parent) for parent in mined_specs],
        "formulas": {
            "parent": "any FAIL/PARTIAL=0; otherwise any UNVERIFIABLE/MISSING=unmeasured; all PASS=1",
            "round_score": "sum(strict_parent_score*parent_weight)/sum(measured_parent_weight)",
            "overall": "equal-weight mean of round scores; complete trajectory and valid rounds required",
            "effective_rate": "sum(measured_parent_weight)/sum(declared_parent_weight)",
            "sota_final_score": "equal-weight mean of merged_final_score over the fixed sota_models set (diagnostic only)",
            "final_band": "below_stretch_count>=sota_required_below -> STRETCH; else none above target_max -> TARGET; none above warning_max -> WARNING; else FAIL",
            "sota_required_below": "how many SOTA models must each be <= stretch_max",
            "final_delta": "sota_public_final-sota_final_score over the same fixed sota_models set",
            "sota_models": "fixed model list from config; never chosen by the scores being measured",
            "overall_delta": "public_overall-overall_score for the fixed sota_models set; diagnostic only",
            "overall_delta_ceiling": "sota_public_final/round_total; hard upper bound of any last-round-only overall_delta",
            "mining_effective": "overall_delta>=delta_min and mined effective_rate>=effective_min; diagnostic only",
            "multi_round_regression": "diagnostic only: rounds_with_drop>=2 and at least one same-parent adjacent-checkpoint regression pair has drop>0",
            "difficulty_target_reached": "diagnostic only: sota overall<=sota_max",
            "delta": "last-round public_average-mined_average; auxiliary diagnostic only",
        },
    }
    provenance = _provenance(
        (
            ("score_current", score_path),
            ("score_history", history_path),
            ("mined", mined_path),
            ("decomposition", decomposition_path),
        ),
        config,
        replay_input,
    )
    report = make_report(
        "stage2",
        task,
        group,
        verdict,
        [s2_1, s2_2, s2_3, s2_4],
        diagnostics=_json_safe(diagnostics),
        provenance=_json_safe(provenance),
    )
    report.update(
        mining_effective=mining_effective,
        difficulty_target_reached=difficulty_target_reached,
        affected_rounds=affected_rounds,
        regression_pairs=regression_pairs,
        rounds_with_drop=rounds_with_drop,
        multi_round_regression=multi_round_regression,
        acceptance_scope=acceptance_scope,
        sota_band_verified=sota_band_verified,
        overall_delta_verified=overall_delta_verified,
        reason=reason,
        next_action=next_action,
    )
    return report


def _fatal_report(
    task: str,
    group: str,
    status: str,
    message: str,
    config: Mapping[str, Any],
    paths: Sequence[tuple[str, Path | None]],
) -> dict[str, Any]:
    checks = [
        make_check(
            check_id,
            status,
            errors=[message] if check_id in {"S2-1", "S2-4"} else [],
            warnings=[message] if check_id in {"S2-2", "S2-3"} else [],
        )
        for check_id in ("S2-1", "S2-2", "S2-3", "S2-4")
    ]
    return make_report(
        "stage2",
        task,
        group,
        status,
        checks,
        diagnostics={"fatal_error": message},
        provenance=_json_safe(_provenance(paths, config)),
    )


def run_stage2(
    task: str,
    group: str,
    score_current: str | Path,
    score_history: str | Path | None = None,
    mined_path: str | Path | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a mining-gate/v1 report; bad input becomes INSUFFICIENT_DATA."""
    task = str(task)
    group = str(group)
    score_path = Path(score_current)
    history_path = Path(score_history) if score_history is not None else None
    mined = Path(mined_path) if mined_path is not None else None
    resolved_config = config or {}
    paths = (("score_current", score_path), ("score_history", history_path), ("mined", mined))
    try:
        return _run_stage2(task, group, score_path, history_path, mined, resolved_config)
    except Stage2InputError as exc:
        return _fatal_report(task, group, "INSUFFICIENT_DATA", str(exc), resolved_config, paths)
    except Exception as exc:
        return _fatal_report(
            task,
            group,
            "FAIL",
            f"internal_error: {type(exc).__name__}: {exc}",
            resolved_config,
            paths,
        )


__all__ = ["STAGE2_DEFAULTS", "Stage2InputError", "run_stage2"]
