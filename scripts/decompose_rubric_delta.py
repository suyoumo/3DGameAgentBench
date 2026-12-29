"""Decompose selected reviewed changed parents; preserve the complete denominator separately."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_decomposition.schema import DecompositionRequest
from app.services.rubric_decomposition.service import decompose_rubrics
from app.services.rubric_design.service import fingerprint
from app.services.scene_harness import write_json
from scripts.review_rubric_revisions import verify_reviewed_revision


def prepare_delta(review, full_request, ids):
    full = DecompositionRequest.model_validate(full_request).model_dump(mode='json')
    binding = verify_reviewed_revision(review, full)
    if not ids or len(set(ids)) != len(ids):
        raise ValueError('delta IDs must be a nonempty unique list')
    declared = [row['id'] for row in full['rubrics']]
    if not set(ids) <= set(declared):
        raise ValueError('delta refers to undeclared parents')
    actual_changes = {before['id'] for before, after in zip(review['original_request']['rubrics'], full['rubrics'])
                      if before['text'] != after['text']}
    if set(review['changed_parent_ids']) != actual_changes:
        raise ValueError('source review changed-parent ledger differs from its exact texts')
    if not set(ids) <= actual_changes:
        raise ValueError('delta selects only independently reviewed changed parents')
    selected = [row for row in full['rubrics'] if row['id'] in set(ids)]
    reduced = {**full, 'rubrics': selected}
    manifest = {**binding, 'status': 'REVIEWED_DELTA_SELECTION_ONLY',
        'full_request_sha256': fingerprint(full), 'selected_request_sha256': fingerprint(reduced),
        'full_declared_parent_ids': declared, 'selected_ids': [row['id'] for row in selected],
        'excluded_ids': [cid for cid in declared if cid not in set(ids)],
        'full_declared_parent_count': len(declared), 'selected_parent_count': len(selected),
        'formal_ranking_ready': False, 'complete_checkpoint_publication': False,
        'scope': 'Selected changed parents only. Unchanged/excluded parents retain the full denominator; no full checkpoint specification is assembled.'}
    return full, reduced, manifest


async def decompose_delta(review, full_request, ids, output, *, group_size=1,
                          harness='codex+gpt-6-astra', timeout=1500, max_attempts=2,
                          decompose=decompose_rubrics, model_call=None):
    full, selected, manifest = prepare_delta(review, full_request, ids)
    if group_size not in [1, 2] or timeout < 1 or max_attempts < 1:
        raise ValueError('group_size must be 1 or 2; timeout and max_attempts positive')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / 'source-review.json', review)
    write_json(output / 'full-reviewed-request.json', full)
    write_json(output / 'selected-request.json', selected)
    write_json(output / 'selection.json', manifest)
    results = []
    for offset in range(0, len(selected['rubrics']), group_size):
        parents = selected['rubrics'][offset:offset + group_size]
        index = len(results) + 1
        dest = output / f'group-{index:02d}'
        request = {**full, 'rubrics': parents}
        # The current schema accepts only a subset as its current rubrics; move
        # complete reviewed current-round text into explicit data context, not
        # future history or a fabricated full publication.
        group_record = {'group': index, 'selected_ids': [row['id'] for row in parents],
            'selected_parent_count': len(parents),
            'excluded_ids': [row['id'] for row in full['rubrics'] if row['id'] not in {p['id'] for p in parents}],
            'selected_request_sha256': fingerprint(request),
            'input_sha256': fingerprint(request), 'full_request_sha256': fingerprint(full),
            'review_sha256': manifest['review_sha256'], 'complete_checkpoint_publication': False,
            'formal_ranking_ready': False}
        write_json(output / f'group-{index:02d}-request.json', request)
        try:
            # Revalidate the archived source before each independent group call.
            gate = verify_reviewed_revision(json.loads((output / 'source-review.json').read_text(encoding="utf-8-sig")),
                json.loads((output / 'full-reviewed-request.json').read_text(encoding="utf-8-sig")))
            if gate['review_sha256'] != manifest['review_sha256']:
                raise ValueError('delta source review changed between groups')
            # Existing worker gets the exact subset; its data-only model receives
            # the full reviewed request through an explicitly archived context.
            async def contextual_call(work, prompt, name, harness_id, call_timeout, **kwargs):
                from app.services.scene_harness import invoke_json
                payload = json.loads((work / 'request.json').read_text(encoding="utf-8-sig"))
                payload['full_reviewed_request_context'] = full
                payload['delta_scope'] = group_record
                write_json(work / 'request.json', payload)
                material_hash = fingerprint(payload)
                raw = await (model_call or invoke_json)(work, prompt + '\nfull_reviewed_request_context仅用于同轮上下文。只拆pending/selected父项，不能新增排除父项或宣称完整CP发布。',
                                                       name, harness_id, call_timeout, **kwargs)
                if fingerprint(json.loads((work / 'request.json').read_text(encoding="utf-8-sig"))) != material_hash:
                    raise ValueError('frozen delta model input changed')
                return raw
            spec = await decompose(request, dest, harness_id=harness, timeout=timeout,
                                   max_attempts=max_attempts, model_call=contextual_call)
            from app.services.rubric_specification import validate_rubric_specification, specification_hash
            validated = validate_rubric_specification(spec)
            if validated['input'] != request:
                raise ValueError('delta specification input differs from its exact selected request')
            if validated['harness'] != harness:
                raise ValueError('delta specification harness differs from the requested worker')
            group_record.update(status='DELTA_GROUP_RETURNED', publication=spec.get('publication'),
                                specification_file=str(dest / 'detailed_rubrics.json'),
                                specification_sha256=specification_hash(validated))
            write_json(dest / 'delta-binding.json', {**manifest, **group_record})
        except Exception as error:
            group_record.update(status='DELTA_GROUP_FAILED', error=f'{type(error).__name__}: {error}')
            if dest.exists():
                write_json(dest / 'delta-binding.json', {**manifest, **group_record})
        results.append(group_record)
        write_json(output / 'status.json', {**manifest, 'groups': results,
            'processed_groups': len(results), 'planned_groups': (len(selected['rubrics']) + group_size - 1) // group_size})
    result = {**manifest, 'status': 'DELTA_GROUPS_PROCESSED', 'groups': results,
              'full_reviewed_request': full, 'selected_request': selected}
    write_json(output / 'delta-bundle.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review', required=True, type=Path)
    parser.add_argument('--input', required=True, type=Path, help='Exact full reviewed-request.json')
    parser.add_argument('--ids', required=True, nargs='+')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--group-size', type=int, choices=[1, 2], default=1)
    parser.add_argument('--harness', default='codex+gpt-6-astra')
    parser.add_argument('--timeout', type=int, default=1500)
    parser.add_argument('--max-attempts', type=int, default=2)
    parser.add_argument('--preflight-only', action='store_true')
    args = parser.parse_args()

    def read(path):
        return json.loads(path.read_text(encoding='utf-8-sig'))

    try:
        review, request = read(args.review), read(args.input)
        if args.preflight_only:
            _, _, manifest = prepare_delta(review, request, args.ids)
            print(json.dumps(manifest))
            return 0
        result = asyncio.run(decompose_delta(review, request, args.ids, args.output,
            group_size=args.group_size, harness=args.harness, timeout=args.timeout,
            max_attempts=args.max_attempts))
    except Exception as error:
        print(f'No reviewed delta bundle: {error}', file=sys.stderr)
        return 1
    print(json.dumps({'status': result['status'], 'groups': len(result['groups']),
        'complete_checkpoint_publication': False, 'output': str(args.output)}))
    return 0 if all(row['status'] == 'DELTA_GROUP_RETURNED' for row in result['groups']) else 1


if __name__ == '__main__':
    sys.exit(main())
