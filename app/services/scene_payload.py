"""Prepare explicit judge transport without changing archived inputs."""
from collections import Counter
from copy import deepcopy
import hashlib
import json
from os.path import commonprefix

from scripts.plan_evaluation import TEMPORAL_OBLIGATION


def scope_atomic_judgment_material(material, scenario_id, atom_id, case_id):
    """Select one judgment without changing its archived plan or captured observations."""
    result = deepcopy(scope_judgment_material(material, [scenario_id]))
    scenarios = result["plan.json"]["scenarios"]
    selected = [row for row in scenarios if row["id"] == scenario_id]
    if len(selected) != 1:
        raise ValueError("single-atom judgment requires one existing scenario")
    checks = selected[0].get("atomic_checks", [])
    target = [row for row in checks if (row["atom_id"], row["case_id"]) == (atom_id, case_id)]
    if len(target) != 1:
        raise ValueError("single-atom judgment requires one existing atom/case binding")
    selected[0]["atomic_checks"] = target
    result["judgment_atomic_scope"] = {
        "scenario_id": scenario_id, "atom_id": atom_id, "case_id": case_id,
        "notice": (
            "Return exactly this one atom/case check in its scenario. Other original "
            "rubrics, atoms, capture-time atomic_checks and prerequisite definitions are "
            "context; they have independent judgment calls. No sibling is unplannable "
            "or waived by this transport projection. The full original specification "
            "and the selected scenario's complete ordered events, images, samples and "
            "actions remain unchanged. Use their original indices. The archived plan "
            "is unchanged; only its requested atomic_checks are projected for this call."),
    }
    return result


def project_single_image_material(material):
    """Hide implementation cues only for one native, non-temporal image check."""
    if any(key in material for key in (
            "evidence_projection", "runtime_value_pool", "runtime_sample_tables", "runtime_row_tables")):
        return material
    request = material.get("request.json") or {}
    specification = request.get("rubric_specification") or {}
    plan = material.get("plan.json") or {}
    scenarios, runtime = plan.get("scenarios", []), material.get("runtime.json", [])
    if len(scenarios) != 1 or len(runtime) != 1:
        return material
    scenario, row = scenarios[0], runtime[0]
    checks = scenario.get("atomic_checks", [])
    if (len(checks) != 1 or row.get("id") != scenario.get("id")
            or plan.get("insertions") or material.get("interventions.json")
            or request.get("atomic_plugin") or scenario.get("depends_on")
            or row.get("depends_on") or scenario.get("missing_reason")
            or scenario.get("prepare_js") != "null"
            or any(row.get(key) for key in (
                "plugin_preparation", "plugin_epoch_allocations", "errors",
                "error_events", "console_errors", "acquisition_failure"))):
        return material
    preparation = row.get("preparation") or {}
    if preparation.get("validated") is not True or preparation.get("expression") != "null":
        return material
    check = checks[0]
    if check.get("prerequisites") or any(check.get(key) is not None for key in (
            "navigation_deadline_ms", "input_duration", "action_response")):
        return material
    atoms = [atom for parent in specification.get("detailed_rubrics", {}).get("rubrics", [])
             for atom in parent.get("atoms", []) if atom.get("id") == check.get("atom_id")]
    if len(atoms) != 1:
        return material
    atom = atoms[0]
    template, contract = atom.get("template") or {}, atom.get("contract") or {}
    evidence = contract.get("evidence") or []
    if (template.get("throughout") or template.get("temporal_mode") is not None
            or TEMPORAL_OBLIGATION.search(
                str(contract.get("expected") or "") + " " + str(template.get("observable") or ""))
            or not evidence or contract.get("evidence_any_of")
            or any(entry.get("kind") != "image" or entry.get("temporal_role") == "context"
                   for entry in evidence)):
        return material
    observations = [observation for key in ("events", "samples") for observation in row.get(key, [])]
    if any(not isinstance(observation, dict)
           or (observation.get("state") is not None and not isinstance(observation["state"], dict))
           or observation.get("read_errors") or observation.get("error") for observation in observations):
        return material

    removed = [key for key in ("source_files", "source_line_references", "source_projections")
               if key in material]
    result = deepcopy({key: value for key, value in material.items() if key not in removed})
    for entry in result.get("source_inventory", {}).get("files", {}).values():
        if "source_text_supplied" in entry:
            entry["source_text_supplied"] = False
    for key in ("events", "samples"):
        for observation in result["runtime.json"][0].get(key, []):
            state = observation.get("state")
            if isinstance(state, dict):
                observation["state"] = ({"phase": state["phase"]}
                    if check.get("required_phase") is not None and "phase" in state else {})

    def digest(value):
        return hashlib.sha256(json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    result["evidence_projection"] = {
        "schema": "single-image-point-transport/v1",
        "atom_id": check["atom_id"], "case_id": check.get("case_id"),
        "input_material_sha256": digest(material),
        "projected_material_sha256": digest(result),
        "removed_fields": removed,
        "notice": (
            "Explicit model-transport projection for one non-temporal image check. "
            "The complete specification, task, history, requirement context and plan are unchanged. "
            "Implementation source text, its line table and source projection text are withheld. "
            "Source inventory and hashes describe archived files, not supplied implementation text. "
            "Only actual state.phase is retained when required_phase needs it; missing/null values "
            "are not supplied or repaired. State cannot establish rendered content. Judge appearance "
            "only from the attached original images, retaining the frozen contract and observation window. "
            "All events, samples, actions, indices, clocks and image aliases remain in their original order. "
            "Do not infer omitted fields or treat projection as PASS evidence. Original files remain archived. "
            "Material hashes identify this function's input/output before this notice and later lossless "
            "transport encoding; they do not replace the full archived evidence identity."),
    }
    return result


def judgment_image_material(work, images):
    """Attach identical PNG bytes once while retaining every original image path."""
    unique, seen, aliases = [], {}, {}
    for image in images:
        path = image.relative_to(work).as_posix()
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        if digest in seen:
            aliases[path] = seen[digest]
        else:
            seen[digest] = path
            unique.append(image)
    material = {"screenshot_files": [image.relative_to(work).as_posix() for image in unique]}
    if aliases:
        material.update(screenshot_aliases=aliases, screenshot_alias_notice=(
            "Attached images correspond to screenshot_files in zero-based order. Each "
            "screenshot_aliases key is an original captured path whose complete PNG bytes "
            "are identical to its value's attached image. Resolve either path to that image. "
            "The observations remain distinct: preserve every runtime event, state, timestamp "
            "and original evidence_ref index. Identical images do not prove continuous coverage "
            "or simultaneous state/image capture. Original files remain archived."))
    return material, unique


def _compact_request_text(material):
    request = material.get("request.json", {})
    specification = request.get("rubric_specification")
    source = specification.get("input") if isinstance(specification, dict) else None
    text = request.get("task_prompt")
    if (not isinstance(text, str) or not text or not isinstance(source, dict)
            or source.get("task_prompt") != text or "request_text_aliases" in material):
        return material
    result = {**material, "request.json": {key: value for key, value in request.items() if key != "task_prompt"},
              "request_text_aliases": {"task_prompt": "rubric_specification.input.task_prompt"},
              "request_text_alias_notice": (
                  "Within request.json, the omitted task_prompt is exactly identical to "
                  "rubric_specification.input.task_prompt. Read that complete text as both fields. "
                  "Only this duplicate is shared; the original request and frozen specification "
                  "remain archived unchanged. No requirements have been summarized or removed.")}
    return result if len(json.dumps(result, ensure_ascii=False)) < len(json.dumps(material, ensure_ascii=False)) else material


def scope_judgment_material(material, scenario_ids):
    """Keep the scoped plan definitions and their prerequisites, not unrelated plans."""
    result = {**material, 'runtime.json': [row for row in material['runtime.json']
                                          if row['id'] in scenario_ids]}
    plan = material.get('plan.json')
    if not plan:
        return result
    scenarios = {row['id']: row for row in plan['scenarios']}
    included = set(scenario_ids)
    pending = list(scenario_ids)
    while pending:
        for dependency in scenarios[pending.pop()].get('depends_on', []):
            if dependency not in included:
                included.add(dependency)
                pending.append(dependency)
    result['plan.json'] = {**plan, 'scenarios': [row for row in plan['scenarios'] if row['id'] in included]}
    result['judgment_plan_scope'] = {
        'included_ids': sorted(included), 'omitted_unrelated_ids': sorted(scenarios.keys() - included),
        'notice': 'Plan projection only: selected scenario definitions and transitive prerequisites '
            'are unchanged. All insertions, frozen criteria and source remain. Return verdicts only '
            'for judgment_scope. Original plan and full runtime remain archived.'}
    return result


def _compact_runtime_subtrees(material):
    runtime = material.get('runtime.json')
    if not runtime:
        return material
    counts, keys = Counter(), set()

    def serialized(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

    def collect(value):
        if isinstance(value, (list, dict)):
            if isinstance(value, dict):
                keys.update(value)
            text = serialized(value)
            if len(text) >= 256:
                counts[text] += 1
            for child in (value.values() if isinstance(value, dict) else value):
                collect(child)

    collect(runtime)
    if not any(count > 1 for count in counts.values()):
        return material
    reference_key = '$arena_runtime_ref'
    while reference_key in keys:
        reference_key += '_'
    values, references = [], {}

    def encode(value):
        if not isinstance(value, (list, dict)):
            return value
        text = serialized(value)
        shared = counts[text] > 1
        if shared and text in references:
            return {reference_key: references[text]}
        encoded = ({key: encode(child) for key, child in value.items()} if isinstance(value, dict)
                   else [encode(child) for child in value])
        if shared:
            references[text] = len(values)
            values.append(encoded)
            return {reference_key: references[text]}
        return encoded

    encoded = encode(runtime)
    result = {**material, 'runtime.json': encoded, 'runtime_value_pool': {
        'encoding': 'lossless_shared_subtrees_v1', 'reference_key': reference_key, 'values': values,
        'instructions': 'Within runtime.json and pool values, an object containing only reference_key '
            'and an integer expands to values[integer], recursively. These are exact shared JSON values, '
            'not missing observations or summaries. All scenarios, events, samples, input records, '
            'timestamps and original indices are preserved. Evidence references still use the original '
            'scenario/event/sample indices. The original runtime.json on disk is unchanged.'}}
    return result if len(serialized(result)) < len(serialized(material)) else material


def _compact_runtime_rows(material):
    """Share named fixed fields and flat row columns, without dropping observations."""
    if not material.get('runtime.json') or 'runtime_row_tables' in material:
        return material
    serialized = lambda value: json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    keys = set()

    def collect_keys(value):
        if isinstance(value, dict):
            keys.update(value)
            for child in value.values():
                collect_keys(child)
        elif isinstance(value, list):
            for child in value:
                collect_keys(child)

    collect_keys(material['runtime.json'])
    reference_key = '$arena_rows'
    while reference_key in keys:
        reference_key += '_'

    def flatten(value, path=()):
        if isinstance(value, dict) and value:
            return [entry for key, child in value.items() for entry in flatten(child, (*path, key))]
        return [(path, value)]

    def restore(entries):
        result = {}
        for path, value in entries:
            if not path:
                return value
            target = result
            for key in path[:-1]:
                target = target.setdefault(key, {})
            target[path[-1]] = value
        return result

    tables = []

    def encode_rows(rows, *, individual=False):
        if not rows or not all(isinstance(row, dict) for row in rows):
            return rows
        groups, active, records = [], {}, []
        for row in rows:
            entries = flatten(row)
            paths = tuple(path for path, _ in entries)
            values = dict(entries)
            index = active.get(paths)
            if index is None or len(groups[index]['rows']) == 256:
                index = len(groups)
                active[paths] = index
                groups.append({'paths': paths, 'fixed': dict(entries), 'rows': []})
            group = groups[index]
            for path in list(group['fixed']):
                if serialized(group['fixed'][path]) != serialized(values[path]):
                    del group['fixed'][path]
            group['rows'].append(values)
            records.append((index, values))
        schemas, vectors, vector_ids = [], [], {}
        for group in groups:
            columns = [path for path in group['paths'] if path not in group['fixed']]
            refs = []
            for path in columns:
                values = [row[path] for row in group['rows']]
                text = serialized(values)
                if text not in vector_ids:
                    vector_ids[text] = len(vectors)
                    unique, ids, indices = [], {}, []
                    for value in values:
                        key = serialized(value)
                        if key not in ids:
                            ids[key] = len(unique)
                            unique.append(value)
                        indices.append(ids[key])
                    choices = [{'values': values}, {'values': unique, 'indices': indices}]
                    for sequence, extra in [(values, {}), (unique, {'indices': indices})]:
                        if all(type(value) in (int, float) for value in sequence):
                            numbers = [serialized(value) for value in sequence]
                            prefix = commonprefix(numbers)
                            if prefix:
                                choices.append({'number_prefix': prefix,
                                                'suffixes': [value[len(prefix):] for value in numbers], **extra})
                    vectors.append(min(choices, key=lambda value: len(serialized(value))))
                refs.append(vector_ids[text])
            schemas.append({'field_order': [list(path) for path in group['paths']],
                            'fixed': restore(list(group['fixed'].items())),
                            'columns': [list(path) for path in columns], 'vector_indices': refs})
        table = {'schemas': schemas, 'record_schemas': [index for index, _ in records],
                 'vectors': vectors}
        index = len(tables)
        replacement = ([{reference_key: [index, i]} for i in range(len(rows))]
                       if individual else {reference_key: index})
        if len(serialized(table)) + len(serialized(replacement)) >= len(serialized(rows)):
            return rows
        tables.append(table)
        return replacement

    runtime = deepcopy(material['runtime.json'])
    for row in runtime:
        if isinstance(row.get('samples'), list):
            row['samples'] = encode_rows(row['samples'])
        events = row.get('events', [])
        for field in ('state', 'capture'):
            selected = [event for event in events if isinstance(event.get(field), dict)]
            encoded = encode_rows([event[field] for event in selected], individual=True)
            for event, value in zip(selected, encoded):
                event[field] = value
        for action in row.get('actions', []):
            wait = action.get('condition_wait')
            if isinstance(wait, dict) and isinstance(wait.get('checks'), list):
                wait['checks'] = encode_rows(wait['checks'])
    if not tables:
        return material
    candidate = {**material, 'runtime.json': runtime, 'runtime_row_tables': {
        'encoding': 'lossless_named_columns_v1', 'reference_key': reference_key,
        'tables': tables,
        'instructions': (
            'Within runtime.json only, an object containing only reference_key and an integer '
            'expands to the entire indexed table; [table_index,row_index] expands to one row. '
            'record_schemas[i] selects the schema for original row i; its row_index is the count of '
            'earlier occurrences of that schema. Its fixed object holds exact common fields; columns '
            'lists literal key paths; vector_indices selects their vectors. If indices is present, '
            'values[indices[row_index]] is its value, otherwise values[row_index]. A numeric vector '
            'may instead contain number_prefix and suffixes: concatenate the prefix and each suffix '
            'as strings, then parse that exact JSON number to obtain values. This is string '
            'factorization, never addition, rounding, interpolation or a time offset. Flatten fixed '
            'by descending nonempty objects only (arrays and empty objects remain literal leaves), '
            'add each column path/value pair, then rebuild all field_order paths in that exact order. '
            'Paths are arrays of literal keys, never dotted expressions. Table values are literal '
            'JSON, never recursively decoded as references. Every original row, sample index, '
            'missing/null distinction, numeric type, timestamp, input, acquisition poll and error '
            'remains exact. No observation is inferred or carried forward. Each storage schema '
            'covers at most256 same-shape rows; it is not a game-state label. '
            'Runtime event/sample indices and screenshot paths are unchanged. Resolve the tables '
            'before applying any separate runtime_value_pool decoder. Original files remain archived.')
    }}
    return candidate if len(serialized(candidate)) < len(serialized(material)) else material


def compact_judgment_material(material):
    """Choose a smaller reversible transport; original request/runtime are never mutated."""
    material = _compact_request_text(material)
    if not material.get('runtime.json') or any(
            key in material for key in ('runtime_value_pool', 'runtime_sample_tables', 'runtime_row_tables')):
        return material

    def serialized(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

    best = _compact_runtime_subtrees(material)
    row_candidate = _compact_runtime_rows(material)
    if len(serialized(row_candidate)) < len(serialized(best)):
        best = row_candidate
    keys = set()

    def collect_keys(value):
        if isinstance(value, dict):
            keys.update(value)
            for child in value.values():
                collect_keys(child)
        elif isinstance(value, list):
            for child in value:
                collect_keys(child)

    collect_keys(material['runtime.json'])
    reference_key = '$arena_sample_table'
    while reference_key in keys:
        reference_key += '_'
    tables, runtime = [], []
    for row in material['runtime.json']:
        samples = row.get('samples')
        if not samples or not isinstance(samples, list) or not all(isinstance(s, dict) for s in samples):
            runtime.append(row)
            continue
        schemas, schema_ids, values, value_ids, records = [], {}, [], {}, []
        for sample in samples:
            schema = tuple(sample)
            if schema not in schema_ids:
                schema_ids[schema] = len(schemas)
                schemas.append(list(schema))
            indices = []
            for value in sample.values():
                text = serialized(value)
                if text not in value_ids:
                    value_ids[text] = len(values)
                    values.append(value)
                indices.append(value_ids[text])
            records.append([schema_ids[schema], indices])
        table = {'schemas': schemas, 'records': records, 'values': values}
        # Small/unique samples need not pay the table overhead.
        if len(serialized(table)) >= len(serialized(samples)):
            runtime.append(row)
            continue
        runtime.append({**row, 'samples': {reference_key: len(tables)}})
        tables.append(table)
    if not tables:
        return best
    candidate = {**material, 'runtime.json': runtime, 'runtime_sample_tables': {
        'encoding': 'lossless_sample_rows_v1', 'reference_key': reference_key, 'tables': tables,
        'instructions': 'First expand runtime_value_pool references within runtime.json and its pool '
            'values only, if present. Then replace each scenario samples object containing only '
            'reference_key and a table index with that table decoded as follows: records[i] is '
            '[schema_index, value_indices]; zip schemas[schema_index] with literal '
            'values[value_indices[j]] to reconstruct sample i. Table values are literal JSON, '
            'never reference objects. Missing keys remain missing; null is an explicit value. '
            'Every original sample and its zero-based sample_index, order, exact times, capture '
            'bounds, read_errors and empty states are preserved. Empty states/read errors do not '
            'prove successful observation. Events and image references are unchanged. '
            'The original runtime.json on disk is unchanged.'}}
    candidate = _compact_runtime_subtrees(candidate)
    return candidate if len(serialized(candidate)) < len(serialized(best)) else best
