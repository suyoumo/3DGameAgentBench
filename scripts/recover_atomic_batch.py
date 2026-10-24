"""Recover admitted frozen captures without replaying games or changing scoring.

Concurrency is local to this process (1..5 jobs, each using the service's at-most
2 simultaneous judge batches). It does not limit other running processes.
"""
import argparse
import asyncio
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import config as app_config
from app.services.rubric_design.direct_calibration import evaluator_hashes
from app.services.scene_harness import evaluate_scenes
from app.services.scene_recovery import validate_recovery
from app.services.scoring import detect_infra_failure


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def tree_hashes(root):
    return {str(p.relative_to(root)): sha(p) for p in sorted(root.rglob('*')) if p.is_file()}


def code_identity():
    return {'services': evaluator_hashes(), 'runner': sha(Path(__file__)),
            'config': sha(Path(app_config.__file__))}


def provider_identity(jobs):
    transport = os.environ.get('ARENA_JUDGE_TRANSPORT', '')
    if transport not in {'', 'codex'}:
        raise ValueError('this CLI supports only Codex transport; alternate judge transports are refused')
    urls = {}
    for name in ('ARENA_CODEX_BASE_URL', 'OPENAI_BASE_URL'):
        url = os.environ.get(name) or None
        if url:
            parsed = urlsplit(url)
            if (parsed.scheme not in {'http', 'https'} or not parsed.netloc
                    or parsed.username is not None or parsed.password is not None
                    or parsed.query or parsed.fragment):
                raise ValueError('gateway URL must be HTTP(S) without credentials, query or fragment')
        urls[name] = url
    presets = {}
    for job in jobs:
        for key in ('harness_id', 'progress_harness'):
            harness = job['validation'][key]
            spec = app_config.get_harness_spec(harness)
            if harness == 'codex+gpt-6.1-sol':
                model = 'gpt-6.1-sol'  # Same explicit rubric-only binding as invoke_json.
            elif spec and spec.binary == 'codex' and '-m' in spec.args_template:
                model = spec.args_template[spec.args_template.index('-m') + 1]
            else:
                raise ValueError('this CLI requires an explicit supported Codex preset')
            raw = json.dumps(asdict(spec) if spec else None, sort_keys=True)
            presets[harness] = {'model': model, 'preset_sha256': hashlib.sha256(raw.encode()).hexdigest()}
    return {'transport': transport, 'gateway_urls': urls,
            'effective_gateway_url': urls['ARENA_CODEX_BASE_URL'] or urls['OPENAI_BASE_URL'] or 'https://api.openai.com/v1',
            'presets': presets}


def load_jobs(manifests):
    """Select exactly one explicit admitted candidate per parent, binding old bytes."""
    jobs, seen, files = [], set(), {}
    for path in manifests:
        path = path.resolve()
        if str(path) in files:
            raise ValueError('duplicate admission manifest')
        files[str(path)] = sha(path)
        manifest = read(path)
        if type(manifest['record_video']) is not bool:
            raise ValueError('record_video must be explicit boolean')
        for row in manifest['rows']:
            candidates = [a for a in row['attempts'] if a.get('admitted') is True]
            if not candidates:
                if row.get('selected_attempt'):
                    raise ValueError('selected attempt is not admitted')
                continue
            if len(candidates) != 1 or row.get('selected_attempt') != candidates[0]['source_attempt']:
                raise ValueError('parent needs exactly one explicit admitted selected attempt')
            cid = row['parent_id']
            if cid in seen:
                raise ValueError('duplicate parent across manifests')
            if not cid or cid in {'.', '..'} or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._' for c in cid):
                raise ValueError('parent ID must be a safe directory name')
            seen.add(cid)
            candidate = candidates[0]
            attempt = Path(candidate['source_attempt']).resolve()
            request = read(attempt / 'request.json')
            if request['entry'] != manifest['entry']:
                raise ValueError('manifest entry differs from frozen request')
            parents = [r['criterion_id'] for r in request['rubric_specification']['detailed_rubrics']['rubrics']]
            if parents != [cid]:
                raise ValueError('candidate specification must own exactly its declared parent')
            validation = dict(source=Path(manifest['source']).resolve(), entry=request['entry'],
                criteria=request['criteria'], prompt=request['task_prompt'],
                rubric_specification=request['rubric_specification'], harness_id=request['judge_harness'],
                progress_harness=request['progress_harness'], record_video=manifest['record_video'])
            jobs.append({'parent_id': cid, 'source_attempt': str(attempt), 'manifest': str(path),
                         'admission_proof': candidate['proof'], 'validation': validation})
    if not jobs:
        raise ValueError('no admitted jobs')
    return jobs, files


def preflight(jobs):
    # All jobs pass before any model can be invoked, including on resume.
    for job in jobs:
        _, proof = validate_recovery(Path(job['source_attempt']), **job['validation'])
        if proof != job['admission_proof']:
            raise ValueError(f"{job['parent_id']}: admission proof/hash differs from frozen capture")


def identity(jobs, manifests, timeout):
    return {'version': 1, 'code': code_identity(), 'manifests': manifests, 'timeout': timeout,
            'provider': provider_identity(jobs),
            'jobs': [{**job, 'validation': {**job['validation'], 'source': str(job['validation']['source'])}}
                     for job in jobs]}


def infrastructure(error):
    kind = str(getattr(error, 'kind', '')).lower()
    message = str(error).lower()
    if kind in {'auth', 'access_denied', 'quota', 'rate_limit', 'binary_missing', 'process_cleanup'}:
        return kind
    detected = detect_infra_failure(message)
    if detected and detected[0] in {'auth', 'access_denied', 'quota'}:
        return detected[0]
    for category, terms in {
        'process_cleanup': ('process_cleanup',),
        'access_denied': ('access_denied', 'access denied', 'permission_denied', 'permission denied'),
        'quota': ('quota', 'insufficient credits', 'insufficient balance'),
        'rate_limit': ('rate_limit', 'rate limit', 'too many requests'),
        'binary_missing': ('binary_missing', 'command not found', 'no such file or directory'),
    }.items():
        if any(term in message for term in terms):
            return category
    return None


def confirm_judges_stopped(folder):
    """Read only new recovery judge records; never kill or trust a stale PID.

    The controller lock does not own orphaned model process groups. A missing
    leader alone is insufficient: its isolated POSIX group must also be gone.
    """
    records = sorted(folder.glob('evidence/attempt-recovery-*/judgment*-process.json'))
    if not records:
        raise ValueError('cannot confirm interrupted judge identity: no new process records; inspect before retry')
    for path in records:
        record = read(path)
        pid = record.get('pid')
        if (type(pid) is not int or pid <= 0
                or record.get('process_scope') != 'posix_process_group'):
            raise ValueError(f'cannot confirm judge process identity in {path}; inspect before retry')
        for check in (os.kill, os.killpg):
            try:
                check(pid, 0)
            except ProcessLookupError:
                continue
            except OSError as error:
                raise ValueError(f'cannot confirm judge process {pid} is stopped; inspect before retry') from error
            raise ValueError(f'judge process/group {pid} is still alive; inspect identity before retry; no process was killed')


@contextmanager
def output_lock(output):
    output.mkdir(parents=True, exist_ok=True)
    with (output / '.batch.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('another process owns this batch output') from error
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


async def run_batch(manifests, output, *, concurrency=1, timeout=1500, dry_run=False,
                    resume=False, retry_blocked=False, evaluator=None):
    if type(concurrency) is not int or not 1 <= concurrency <= 5 or timeout <= 0:
        raise ValueError('concurrency must be 1..5 and timeout positive')
    if retry_blocked and not resume:
        raise ValueError('--retry-blocked requires --resume')
    jobs, manifest_hashes = load_jobs(manifests)
    output = output.resolve()
    for job in jobs:
        for frozen in (job['validation']['source'], Path(job['source_attempt'])):
            if output.is_relative_to(frozen) or frozen.is_relative_to(output):
                raise ValueError('output must be separate from original source/capture trees')
    preflight(jobs)
    frozen_identity = identity(jobs, manifest_hashes, timeout)
    state_path = output / 'batch.json'

    def prepare_state():
        if resume:
            state = read(state_path)
            if state['identity'] != frozen_identity:
                raise ValueError('resume identity/code/manifest/scope/harness/hash mismatch')
            for record in state['jobs']:
                if record['status'] == 'SUCCESS':
                    folder = output / record['attempts'][-1]['directory']
                    actual = {str((folder / name).relative_to(output)): digest
                              for name, digest in tree_hashes(folder).items()}
                    if actual != record['output_sha256']:
                        raise ValueError('completed output hash changed; refusing reuse')
                elif record['status'] == 'RUNNING':
                    confirm_judges_stopped(output / record['attempts'][-1]['directory'])
                    record['status'] = 'BLOCKED_INTERRUPTED'
                    record['attempts'][-1].update(status='BLOCKED_INTERRUPTED',
                        error='Previous runner stopped without completing this trial; retained unchanged.',
                        game_failure=False)
                elif record['status'] in {'BLOCKED_INTERRUPTED', 'BLOCKED_CLEANUP'}:
                    confirm_judges_stopped(output / record['attempts'][-1]['directory'])
            if not retry_blocked and (state.get('infrastructure_blocker') or any(
                    r['status'] in {'BLOCKED_INFRASTRUCTURE', 'BLOCKED_INTERRUPTED', 'BLOCKED_CLEANUP'} for r in state['jobs'])):
                raise ValueError('blocked batch requires explicit --resume --retry-blocked')
            return state
        if state_path.exists() or (output.exists() and any(p.name != '.batch.lock' for p in output.iterdir())):
            raise ValueError('output is not empty; use --resume with the same identity')
        return {'identity': frozen_identity, 'jobs': [
            {'parent_id': j['parent_id'], 'status': 'PENDING', 'attempts': []} for j in jobs],
            'infrastructure_blocker': None, 'game_failure_inferred': False}

    if dry_run:
        state = prepare_state()
        return {'dry_run': True, 'identity': frozen_identity,
                'jobs': [{'parent_id': r['parent_id'], 'status': r['status']} for r in state['jobs']]}
    with output_lock(output):
        state = prepare_state()
        state['infrastructure_blocker'] = None
        save(state_path, state)
        pending = [(job, record) for job, record in zip(jobs, state['jobs'])
                   if record['status'] == 'PENDING' or
                   (retry_blocked and record['status'] in {'BLOCKED_INFRASTRUCTURE', 'BLOCKED_INTERRUPTED', 'BLOCKED_CLEANUP'})]
        running = set()
        evaluate = evaluator or evaluate_scenes

        async def run_one(job, record):
            number = len(record['attempts']) + 1
            folder = output / job['parent_id'] / f'trial-{number:03}'
            folder.mkdir(parents=True, exist_ok=False)
            attempt = {'directory': str(folder.relative_to(output)), 'status': 'RUNNING'}
            record['attempts'].append(attempt)
            record['status'] = 'RUNNING'
            save(state_path, state)
            try:
                # Recheck frozen source/code/manifest immediately before dispatch.
                if identity(jobs, {p: sha(Path(p)) for p in manifest_hashes}, timeout) != frozen_identity:
                    raise ValueError('frozen code or manifest changed before dispatch')
                preflight([job])
                results, meta = await evaluate(**job['validation'], destination=folder / 'evidence',
                    recovery_from=Path(job['source_attempt']), timeout=timeout, max_attempts=1)
                matches = [r for r in results if r.get('criterion_id') == job['parent_id']]
                if len(matches) != 1:
                    raise ValueError('recovery did not return exactly one owning parent result')
                if identity(jobs, {p: sha(Path(p)) for p in manifest_hashes}, timeout) != frozen_identity:
                    raise ValueError('frozen code or manifest changed during recovery')
                preflight([job])
                save(folder / 'result.json', {'results': results, 'meta': meta,
                    'source_attempt': job['source_attempt'], 'game_failure_inferred_from_error': False})
                attempt['status'] = record['status'] = 'SUCCESS'
            except Exception as error:
                category = infrastructure(error)
                attempt.update(status=('BLOCKED_CLEANUP' if category == 'process_cleanup' else
                                       'BLOCKED_INFRASTRUCTURE' if category else 'FAILED'),
                               error=f'{type(error).__name__}: {error}', game_failure=False)
                record['status'] = attempt['status']
                if category:
                    state['infrastructure_blocker'] = {'kind': category, 'parent_id': job['parent_id'],
                                                       'error': attempt['error'], 'game_failure': False}
                save(folder / 'failure.json', attempt)
            finally:
                record['output_sha256'] = {str((folder / name).relative_to(output)): digest
                                          for name, digest in tree_hashes(folder).items()}
                save(state_path, state)

        while pending or running:
            while pending and len(running) < concurrency and not state['infrastructure_blocker']:
                job, record = pending.pop(0)
                running.add(asyncio.create_task(run_one(job, record)))
            if not running:
                break
            done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        save(state_path, state)
        return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, nargs='+', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--concurrency', type=int, choices=range(1, 6), default=1)
    parser.add_argument('--timeout', type=int, default=1500)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--retry-blocked', action='store_true', help='Explicitly retry infra/interrupted jobs in NEW trials, retaining old evidence')
    args = parser.parse_args()
    state = asyncio.run(run_batch(args.manifest, args.output, concurrency=args.concurrency,
        timeout=args.timeout, dry_run=args.dry_run, resume=args.resume, retry_blocked=args.retry_blocked))
    print(json.dumps({'dry_run': args.dry_run, 'output': str(args.output.resolve()),
                      'jobs': [{'parent_id': r['parent_id'], 'status': r['status'],
                                'attempts': len(r.get('attempts', []))} for r in state['jobs']],
                      'infrastructure_blocker': state.get('infrastructure_blocker')}, ensure_ascii=False))
    if state.get('infrastructure_blocker'):
        raise SystemExit(3)
    if not args.dry_run and any(r['status'] != 'SUCCESS' for r in state['jobs']):
        raise SystemExit(2)


if __name__ == '__main__':
    main()
