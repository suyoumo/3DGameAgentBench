"""One-time exporter: turn audit_goal_progress.py (v1) hardcoded constants into
an external, data-driven layer plan for audit_goal_progress_v2.py.

The v1 script hardcodes 145 output->manifest mappings plus registry/resource
lists as Python literals (the "new batch breaks the final report chain" blocker
called out by the v8a/v7 reviews). The v2 engine keeps layer SEMANTICS but
sources layer MEMBERSHIP from audit-layer-plan-hardbench37-v1.json and resolves
every manifest binding automatically from frozen-batch.json manifest_sha256,
so new batches require zero edits.

Run:  python3 -I export_layer_plan.py [--output audit-layer-plan-hardbench37-v1.json]

This script imports v1 read-only; it never runs v1's main() and writes only the
plan JSON plus a resolution self-check report on stdout.
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def rel(path):
    path = Path(path)
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path.resolve())


def mapping_layer(name, constant, mappings):
    return {
        'constant': constant,
        'name': name,
        'kind': 'group',
        'outputs': [rel(output) for output in mappings],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default=str(HERE / 'audit-layer-plan-hardbench37-v1.json'))
    args = parser.parse_args()

    sys.path.insert(0, str(ROOT))
    import audit_goal_progress as v1  # noqa: E402  (read-only import)

    layers = [
        mapping_layer('step_v8', 'STEP_OUTPUTS', v1.STEP_OUTPUTS),
        mapping_layer('minimax_v10', 'MINIMAX_OUTPUTS', v1.MINIMAX_OUTPUTS),
        mapping_layer('minimax_v11', 'MINIMAX_RECOVERY_OUTPUTS', v1.MINIMAX_RECOVERY_OUTPUTS),
        mapping_layer('minimax_v11_priority', 'MINIMAX_RECOVERY_PRIORITY_OUTPUTS',
                      v1.MINIMAX_RECOVERY_PRIORITY_OUTPUTS),
        mapping_layer('minimax_v12', 'MINIMAX_PARTIAL_OUTPUTS', v1.MINIMAX_PARTIAL_OUTPUTS),
        mapping_layer('minimax_judgment_priority', 'MINIMAX_JUDGMENT_PRIORITY_OUTPUTS',
                      v1.MINIMAX_JUDGMENT_PRIORITY_OUTPUTS),
        mapping_layer('minimax_t097_v27_lineage', 'MINIMAX_T097_V27_LINEAGE_OUTPUTS',
                      v1.MINIMAX_T097_V27_LINEAGE_OUTPUTS),
        mapping_layer('minimax_fresh_v15', 'MINIMAX_FRESH_OUTPUTS', v1.MINIMAX_FRESH_OUTPUTS),
        mapping_layer('minimax_fresh_v21_priority', 'MINIMAX_FRESH_PRIORITY_OUTPUTS',
                      v1.MINIMAX_FRESH_PRIORITY_OUTPUTS),
        mapping_layer('minimax_failed_v27_priority', 'MINIMAX_FAILED_V27_PRIORITY_OUTPUTS',
                      v1.MINIMAX_FAILED_V27_PRIORITY_OUTPUTS),
        mapping_layer('minimax_infrastructure_v28_priority',
                      'MINIMAX_INFRASTRUCTURE_V28_PRIORITY_OUTPUTS',
                      v1.MINIMAX_INFRASTRUCTURE_V28_PRIORITY_OUTPUTS),
        mapping_layer('minimax_targeted_v29_priority', 'MINIMAX_TARGETED_V29_PRIORITY_OUTPUTS',
                      v1.MINIMAX_TARGETED_V29_PRIORITY_OUTPUTS),
        mapping_layer('minimax_infrastructure_v30_b_priority',
                      'MINIMAX_INFRASTRUCTURE_V30_PRIORITY_OUTPUTS',
                      v1.MINIMAX_INFRASTRUCTURE_V30_PRIORITY_OUTPUTS),
    ]
    for version in ('V33', 'V34', 'V35', 'V36', 'V37', 'V38', 'V40', 'V45'):
        constant = f'MINIMAX_TARGETED_{version}_PRIORITY_OUTPUTS'
        layers.append(mapping_layer(f'minax_targeted_{version.lower()}_priority'
                                    .replace('minax', 'minimax'),
                                    constant, getattr(v1, constant)))
    layers.append(mapping_layer('step_zero_vote_v24_priority',
                                'STEP_ZERO_VOTE_PRIORITY_OUTPUTS',
                                v1.STEP_ZERO_VOTE_PRIORITY_OUTPUTS))
    layers.append({
        'constant': 'STEP_ZERO_VOTE_HISTORICAL_OUTPUTS',
        'name': 'step_zero_vote_v23_historical',
        'kind': 'latest_history',
        'outputs': [rel(output) for output in v1.STEP_ZERO_VOTE_HISTORICAL_OUTPUTS],
    })
    layers.append({
        'constant': 'CONTINUATION_OUTPUTS',
        'name': 'continuation',
        'kind': 'continuation',
        'outputs': [rel(output) for output in v1.CONTINUATION_OUTPUTS],
    })
    layers.append({
        'constant': 'T095_PRIORITY_OUTPUTS',
        'name': 't095_priority',
        'kind': 't095_priority',
        'entries': [
            {'name': name, 'outputs': [rel(output) for output in mappings],
             'allowed_parents': sorted([task, parent] for task, parent in allowed)}
            for name, mappings, allowed in v1.T095_PRIORITY_OUTPUTS
        ],
    })

    resource_only = {
        'STEP_T092_HISTORICAL_RESOURCE_OUTPUTS':
            [rel(p) for p in v1.STEP_T092_HISTORICAL_RESOURCE_OUTPUTS],
        'STEP_T100_HISTORICAL_RESOURCE_OUTPUTS':
            [rel(p) for p in v1.STEP_T100_HISTORICAL_RESOURCE_OUTPUTS],
        'STEP_LATEST_HISTORICAL_RESOURCE_OUTPUTS':
            [rel(p) for p in v1.STEP_LATEST_HISTORICAL_RESOURCE_OUTPUTS],
        'STEP_V36_ORIGINAL_RESOURCE_OUTPUTS':
            [rel(p) for p in v1.STEP_V36_ORIGINAL_RESOURCE_OUTPUTS],
        'MINIMAX_T115_V36_HISTORICAL_RESOURCE_OUTPUTS':
            [rel(p) for p in v1.MINIMAX_T115_V36_HISTORICAL_RESOURCE_OUTPUTS],
        'MINIMAX_V34_FAILED_RESOURCE_OUTPUTS':
            [rel(p) for p in v1.MINIMAX_V34_FAILED_RESOURCE_OUTPUTS],
        'MINIMAX_V37_FAILED_RESOURCE_OUTPUTS':
            [rel(p) for p in v1.MINIMAX_V37_FAILED_RESOURCE_OUTPUTS],
        'MINIMAX_INFRASTRUCTURE_V26_RESOURCE_OUTPUTS':
            [rel(p) for p in v1.MINIMAX_INFRASTRUCTURE_V26_RESOURCE_OUTPUTS],
    }

    plan = {
        'schema': 'hardbench37-audit-layer-plan/v2',
        'exported_from': 'audit_goal_progress.py (v1, hardbench35-final-20261111)',
        'exported_at': datetime.now(timezone.utc).isoformat(),
        'root': str(ROOT),
        'continuation_parser': {
            'path': rel(v1.CONTINUATION_JSON_PARSER),
            'sha256': v1.CONTINUATION_JSON_PARSER_SHA256,
        },
        'extra_roots': [
            {'name': 't095_repair', 'root': str(v1.T095_REPAIR_ROOT),
             'scan_depth': 3},
        ],
        'base_outputs': list(v1.BASE_OUTPUTS),
        'layers': layers,
        'resource_only': resource_only,
        'registries': {
            'fresh_v21_source_audit': rel(v1.MINIMAX_FRESH_PRIORITY_SOURCE_AUDIT),
            'quality_hold': rel(v1.QUALITY_HOLD_REGISTRY),
            'supplemental_quality_hold': rel(v1.SUPPLEMENTAL_QUALITY_HOLD_REGISTRY),
            'coverage_quality_hold': rel(v1.REVIEWED_COVERAGE_HOLD_REGISTRY),
            'sourceproof_quality_hold': rel(v1.REVIEWED_SOURCEPROOF_HOLD_REGISTRY),
            'h11_quality_hold': rel(v1.REVIEWED_H11_HOLD_REGISTRY),
            't151_coverage_review_report': rel(v1.T151_COVERAGE_REVIEW_REPORT),
            't151_coverage_review_actor': str(v1.T151_COVERAGE_REVIEW_ACTOR),
            'event_evidence_hold': rel(v1.EVENT_EVIDENCE_HOLD_REGISTRY),
            'rubric_contract_review': {rel(path): key
                                       for path, key in v1.RUBRIC_CONTRACT_REVIEW_REGISTRIES.items()},
            'rubric_final_review': [rel(path) for path in v1.RUBRIC_FINAL_REVIEW_REGISTRIES.values()],
            't121_h04_final_review': rel(v1.T121_H04_FINAL_REVIEW),
        },
        'rubric_contract_review_actions': list(v1.RUBRIC_CONTRACT_REVIEW_ACTIONS),
    }

    # New-batch cutoff: the newest finish timestamp over every plan-known batch
    # that currently has a progress.json. Unknown batches remain report-only
    # unless the orchestrator has written a matching publication approval and
    # the audit's continuation validation accepts the whole batch.
    known = [ROOT / rel_path for layer in layers
             for rel_path in ([e for entry in layer.get('entries', []) for e in entry['outputs']]
                              if layer['kind'] == 't095_priority' else layer['outputs'])]
    known += [ROOT / name for name in v1.BASE_OUTPUTS]
    known += [ROOT / p for paths in resource_only.values() for p in paths]
    finishes = []
    for output in known:
        progress_path = output / 'progress.json'
        if not progress_path.is_file():
            continue
        finished = json.loads(progress_path.read_text()).get('finished_at')
        if finished:
            finishes.append(finished)
    cutoff = max(finishes)
    plan['new_batch_policy'] = {
        'cutoff': cutoff,
        'cutoff_basis': 'max finished_at over plan-known batches with progress.json',
        'post_cutoff_action': (
            'require FINISHED, verified orchestrator publication approval, '
            'and continuation validation before whole-parent replacement'
        ),
        'pre_cutoff_action': 'report as discovered_unregistered_batches; never selected',
    }

    raw = (json.dumps(plan, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    Path(args.output).write_bytes(raw)
    print(json.dumps({
        'output': args.output,
        'sha256': hashlib.sha256(raw).hexdigest(),
        'layers': len(layers),
        'mapped_outputs': sum(len(layer['outputs']) for layer in layers
                              if layer['kind'] != 't095_priority')
                         + sum(len(entry['outputs']) for layer in layers
                               if layer['kind'] == 't095_priority'
                               for entry in layer['entries']),
        'resource_only_outputs': sum(len(v) for v in resource_only.values()),
        'new_batch_cutoff': cutoff,
    }, ensure_ascii=False))


if __name__ == '__main__':
    main()
