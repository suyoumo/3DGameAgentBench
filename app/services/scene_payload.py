"""Losslessly share repeated runtime JSON subtrees in judge transport only."""
from collections import Counter
import json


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


def compact_judgment_material(material):
    """Choose a smaller reversible transport; original runtime is never mutated."""
    if not material.get('runtime.json') or any(
            key in material for key in ('runtime_value_pool', 'runtime_sample_tables')):
        return material

    def serialized(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

    best = _compact_runtime_subtrees(material)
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
