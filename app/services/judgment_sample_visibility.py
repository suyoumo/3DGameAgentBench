"""Verify original sample indices against the rows in one judge request."""
import json


def sample_visibility(material):
    if not isinstance(material, dict):
        raise ValueError("invalid judge request data object")
    meta = material.get("judgment_sample_thinning")
    blocks = material.get("runtime_observation_blocks")
    sparse = "judgment_sample_thinning" in material
    if not sparse and not blocks:
        return None
    runtime = material.get("runtime.json", [])
    if not isinstance(runtime, list) or not isinstance(blocks, dict):
        raise ValueError("invalid judgment sample transport")
    if sparse and (not isinstance(meta, dict) or len(runtime) != 1
                   or meta.get("schema") != "deterministic-sample-thinning/v1"):
        raise ValueError("invalid judgment sample thinning scope")
    for row in runtime:
        if not isinstance(row, dict):
            raise ValueError("invalid judgment runtime scenario")
        ref = row.get("samples")
        if not isinstance(ref, dict) or not blocks or set(ref) != {blocks.get("reference_key")}:
            continue
        try:
            index = ref[blocks["reference_key"]]
            if type(index) is not int or not 0 <= index < len(blocks["tables"]):
                raise ValueError("invalid judgment samples table reference")
            table = blocks["tables"][index]
            count = table["row_count"]
            ids = [entry["row_index"] for block in table["blocks"] for entry in block["rows"]]
        except (IndexError, KeyError, TypeError) as error:
            raise ValueError("malformed judgment samples table") from error
        if (type(count) is not int or count < 0 or any(type(i) is not int or not 0 <= i < count for i in ids)
                or any(a >= b for a, b in zip(ids, ids[1:]))):
            raise ValueError("invalid original indices in judgment samples table")
        if meta is None:
            if len(ids) != count:
                raise ValueError("undeclared omissions in judgment samples table")
            continue
        omitted = [[a + 1, b - 1] for a, b in zip([-1, *ids], [*ids, count]) if b > a + 1]
        ranges = meta.get("omitted_sample_ranges")
        if (not ids or not omitted or not isinstance(row.get("id"), str) or not row["id"]
                or meta.get("scenario_id") != row["id"]
                or type(meta.get("original_sample_count")) is not int or meta["original_sample_count"] != count
                or type(meta.get("supplied_sample_count")) is not int or meta["supplied_sample_count"] != len(ids)
                or ranges != omitted or any(type(i) is not int for pair in ranges for i in pair)):
            raise ValueError("sample thinning declaration differs from supplied rows")
        return {"scenario_id": row["id"], "original_sample_count": count, "visible_indices": frozenset(ids)}
    if meta is not None:
        raise ValueError("sample thinning without a readable samples table")
    return None


def visibility_from_prompt(prompt):
    from app.services.scene_harness import MODEL_DATA_NOTE
    # Newlines in JSON strings are escaped. The last literal host separator
    # precedes the real payload even when repair feedback quotes an old prompt.
    _, marker, suffix = prompt.rpartition(MODEL_DATA_NOTE)
    if not marker:
        return None  # Older unprojected requests used plain text.
    start = suffix.find("{")
    if start < 0:
        raise ValueError("judge request has no material after its data separator")
    return sample_visibility(json.loads(suffix[start:]))


def validate_check_visibility(visibility, scenario_id, check, *, original_count=None):
    if visibility is None:
        return
    if (scenario_id != visibility["scenario_id"]
            or original_count is not None and original_count != visibility["original_sample_count"]):
        raise ValueError("sample visibility does not match this runtime scenario")
    refs = check.get("evidence_refs", [])
    if not isinstance(refs, list):
        raise ValueError("evidence_refs must be an array")
    for ref in refs:
        if isinstance(ref, dict) and "sample_index" in ref:
            i = ref["sample_index"]
            if type(i) is not int or i not in visibility["visible_indices"]:
                raise ValueError(f"sample_index {i!r} was not supplied to this judge invocation")
