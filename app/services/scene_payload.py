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


def compact_judgment_material(material):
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
