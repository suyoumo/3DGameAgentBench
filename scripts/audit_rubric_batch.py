"""Run independent parent audits for a version-bound CP manifest, preserving failures."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_decomposition.schema import DecompositionRequest
from app.services.rubric_design.parent_audit import audit_parent_rubrics, verify_parent_audit
from app.services.rubric_design.schema import Capabilities
from app.services.rubric_design.service import fingerprint
from app.services.scene_harness import write_json
from app.services.scoring import JudgeUnmeasurable


def prepare(manifest_file):
    manifest_file = Path(manifest_file).resolve()
    manifest = json.loads(manifest_file.read_text(encoding='utf-8-sig'))
    rows, seen = [], set()
    for item in manifest['requests']:
        task = item['task_id']
        if not re.fullmatch(r'[TU]\d{3}', task):
            raise ValueError('task_id must be a safe task key')
        path = Path(item['input'])
        path = path if path.is_absolute() else manifest_file.parent / path
        request = DecompositionRequest.model_validate_json(path.read_text(encoding='utf-8-sig'))
        key = (task, request.checkpoint)
        if key in seen:
            raise ValueError('duplicate task/checkpoint in batch')
        seen.add(key)
        rows.append({'task_id': task, 'checkpoint': request.checkpoint,
                     'request': request.model_dump(mode='json'),
                     'input_path': str(path.resolve()),
                     'input_sha256': fingerprint(request.model_dump(mode='json'))})
    if not rows:
        raise ValueError('batch has no requests')
    capabilities = Capabilities.model_validate(manifest.get('capabilities') or {}).model_dump(mode='json')
    return rows, capabilities


async def run(manifest_file, output, *, harness='codex+gpt-6-astra', timeout=900,
              max_attempts=2, concurrency=2, resume=False, audit=audit_parent_rubrics):
    rows, capabilities = prepare(manifest_file)
    if not 1 <= concurrency <= 4:
        raise ValueError('concurrency must be between 1 and 4')
    if timeout < 1 or max_attempts < 1:
        raise ValueError('timeout and max_attempts must be positive')
    output = Path(output).resolve()
    binding = {'requests': [{k: r[k] for k in ['task_id', 'checkpoint', 'input_sha256']} for r in rows],
               'capabilities': capabilities, 'harness': harness,
               'timeout': timeout, 'max_attempts': max_attempts}
    if output.exists():
        if not resume:
            raise FileExistsError('batch output exists; explicit --resume required')
        if json.loads((output/'batch-input.json').read_text(encoding="utf-8-sig")) != binding:
            raise ValueError('batch resume input, capabilities or settings changed')
    else:
        output.mkdir(parents=True)
        write_json(output/'batch-input.json', binding)
    semaphore = asyncio.Semaphore(concurrency)
    results = {}

    async def execute(row):
        name = f'{row["task_id"]}/CP{row["checkpoint"]:02d}'
        dest = output / row['task_id'] / f'CP{row["checkpoint"]:02d}'
        record = {k: row[k] for k in ['task_id', 'checkpoint', 'input_sha256']}
        async with semaphore:
            if (dest/'parent-audit.json').exists():
                try:
                    artifact = json.loads((dest/'parent-audit.json').read_text(encoding="utf-8-sig"))
                    if fingerprint(artifact['original_request']) != row['input_sha256']:
                        raise ValueError('completed audit source changed')
                    if fingerprint({k:v for k,v in artifact.items() if k!='audit_sha256'}) != artifact['audit_sha256']:
                        raise ValueError('completed audit artifact changed')
                    if artifact['harness'] != harness or artifact['context']['capabilities'] != capabilities:
                        raise ValueError('completed audit harness or capabilities changed')
                    from app.services.rubric_design.parent_audit import _reviewed_parent_draft
                    _reviewed_parent_draft(artifact)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    record.update(status='AUDIT_INVALID', error=f'{type(error).__name__}: {error}')
                    results[name] = record
                    write_json(output/'status.json', {'results':results,'completed':len(results),'total':len(rows)})
                    return
            elif dest.exists():
                record.update(status='AUDIT_INCOMPLETE', error='Prior failed/incomplete call retained; use a new output for controlled retry.')
                results[name] = record
                write_json(output/'status.json', {'results':results,'completed':len(results),'total':len(rows)})
                return
            else:
                try:
                    artifact = await audit(row['request'], dest, capabilities=capabilities,
                                           harness_id=harness, timeout=timeout,
                                           max_attempts=max_attempts)
                except (OSError, ValueError, RuntimeError, TimeoutError, JudgeUnmeasurable) as error:
                    record.update(status='AUDIT_FAILED', error=f'{type(error).__name__}: {error}')
                    results[name] = record
                    write_json(output/'status.json', {'results':results,'completed':len(results),'total':len(rows)})
                    return
            if artifact['harness'] != harness or artifact['context']['capabilities'] != capabilities:
                record.update(status='AUDIT_INVALID', error='Audit harness or capabilities differ from this batch.')
                results[name] = record
                write_json(output/'status.json', {'results':results,'completed':len(results),'total':len(rows)})
                return
            record.update(status=artifact['status'], dispositions=artifact['dispositions'],
                          audit_sha256=artifact['audit_sha256'],
                          has_corrected_request=artifact['corrected_request_sha256'] is not None)
            if record['has_corrected_request']:
                try:
                    corrected = json.loads((dest/'corrected-request.json').read_text(encoding="utf-8-sig"))
                    verify_parent_audit(artifact, corrected, allow_capability_gaps=True)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    record.update(status='AUDIT_INVALID', error=f'{type(error).__name__}: {error}', has_corrected_request=False)
            results[name] = record
            write_json(output/'status.json', {'results':results,'completed':len(results),'total':len(rows)})

    await asyncio.gather(*(execute(row) for row in rows))
    reviewed = sum(r['status']=='REVIEWED_PARENT_AUDIT' for r in results.values())
    exportable = sum(r.get('has_corrected_request',False) for r in results.values())
    summary = {'status':'BATCH_PROCESSING_COMPLETE', 'requests':len(rows),
               'reviewed_requests':reviewed, 'exportable_requests':exportable,
               'all_audits_reviewed':reviewed==len(rows), 'all_requests_exportable':exportable==len(rows),
               'results':[results[f'{r["task_id"]}/CP{r["checkpoint"]:02d}'] for r in rows],
               'formal_ranking_ready':False}
    write_json(output/'summary.json', summary)
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--harness', default='codex+gpt-6-astra')
    p.add_argument('--timeout', type=int, default=900)
    p.add_argument('--max-attempts', type=int, default=2)
    p.add_argument('--concurrency', type=int, default=2)
    p.add_argument('--resume', action='store_true')
    p.add_argument('--preflight-only', action='store_true')
    args = p.parse_args()
    if args.timeout < 1 or args.max_attempts < 1 or not 1 <= args.concurrency <= 4:
        p.error('timeout/max-attempts must be positive and concurrency must be 1..4')
    if args.preflight_only:
        rows,_ = prepare(args.manifest)
        print(json.dumps({'requests':len(rows),'parents':sum(len(r['request']['rubrics']) for r in rows)}))
        return
    result = asyncio.run(run(args.manifest,args.output,harness=args.harness,timeout=args.timeout,
                             max_attempts=args.max_attempts,concurrency=args.concurrency,resume=args.resume))
    print(json.dumps({'requests':result['requests'],'summary':str(args.output/'summary.json')}))


if __name__=='__main__':
    main()
