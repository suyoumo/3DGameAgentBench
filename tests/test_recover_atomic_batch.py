import asyncio
import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import recover_atomic_batch as batch


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture
def manifests(tmp_path, monkeypatch):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    calls = []

    def validate(attempt, **kwargs):
        calls.append(str(attempt))
        proof = {'source_file_sha256': batch.tree_hashes(attempt),
                 'source_sha256': batch.tree_hashes(kwargs['source'])}
        return None, proof

    monkeypatch.setattr(batch, 'validate_recovery', validate)
    rows = []
    for index in range(6):
        cid = f'C{index}'
        attempt = tmp_path / 'old' / cid
        write(attempt / 'request.json', {'entry': 'index.html', 'criteria': [{'id': cid}],
            'task_prompt': 'original scope', 'judge_harness': 'codex+gpt-6-astra',
            'progress_harness': 'codex+gpt-5.6-sol',
            'rubric_specification': {'detailed_rubrics': {'rubrics': [{'criterion_id': cid}]}}})
        proof = validate(attempt, source=source)[1]
        admitted = index < 2
        rows.append({'parent_id': cid, 'selected_attempt': str(attempt) if admitted else None,
                     'attempts': [{'source_attempt': str(attempt), 'admitted': admitted,
                                   **({'proof': proof} if admitted else {'rejection': 'incomplete'})}]})
    path = tmp_path / 'admission.json'
    write(path, {'source': str(source), 'entry': 'index.html', 'record_video': False, 'rows': rows})
    calls.clear()
    return path, source, calls


def test_filters_four_rejections_and_dry_run_preflights_every_job(manifests, tmp_path):
    path, _, calls = manifests
    output = tmp_path / 'output'
    result = asyncio.run(batch.run_batch([path], output, dry_run=True))
    assert [r['parent_id'] for r in result['jobs']] == ['C0', 'C1']
    assert len(calls) == 2
    assert not output.exists()


def evaluator(calls):
    async def evaluate(**kwargs):
        calls.append(kwargs)
        assert kwargs['record_video'] is False and kwargs['max_attempts'] == 1
        assert kwargs['harness_id'] == 'codex+gpt-6-astra'
        assert kwargs['progress_harness'] == 'codex+gpt-5.6-sol'
        folder = kwargs['destination'] / 'attempt-recovery-fake'
        write(folder / 'judgment-process.json', {'model': 'frozen-model'})
        return [{'criterion_id': kwargs['criteria'][0]['id'], 'passed': True}], {'directory': folder.name}
    return evaluate


def test_success_resume_reuses_hash_bound_outputs(manifests, tmp_path):
    path, _, calls = manifests
    model = []
    output = tmp_path / 'output'
    first = asyncio.run(batch.run_batch([path], output, evaluator=evaluator(model)))
    assert len(model) == 2 and all(r['status'] == 'SUCCESS' for r in first['jobs'])
    second = asyncio.run(batch.run_batch([path], output, resume=True, evaluator=evaluator(model)))
    assert len(model) == 2 and second['jobs'] == first['jobs']
    assert all(any('judgment-process.json' in p for p in r['output_sha256']) for r in first['jobs'])
    file = next(output.rglob('result.json'))
    file.write_text('changed')
    with pytest.raises(ValueError, match='output hash changed'):
        asyncio.run(batch.run_batch([path], output, resume=True))


@pytest.mark.parametrize('mutation', ['scope', 'harness', 'source', 'manifest', 'code'])
def test_resume_refuses_frozen_identity_changes(manifests, tmp_path, monkeypatch, mutation):
    path, source, _ = manifests
    output = tmp_path / 'output'
    asyncio.run(batch.run_batch([path], output, evaluator=evaluator([])))
    data = batch.read(path)
    attempt = Path(data['rows'][0]['selected_attempt'])
    if mutation in {'scope', 'harness'}:
        request = batch.read(attempt / 'request.json')
        request['task_prompt' if mutation == 'scope' else 'judge_harness'] = 'changed'
        write(attempt / 'request.json', request)
    elif mutation == 'source':
        (source / 'index.html').write_text('changed')
    elif mutation == 'manifest':
        data['diagnostic_note'] = 'changed'
        write(path, data)
    else:
        monkeypatch.setattr(batch, 'code_identity', lambda: {'changed': True})
    with pytest.raises(ValueError, match='proof/hash differs|mismatch'):
        asyncio.run(batch.run_batch([path], output, resume=True))


@pytest.mark.parametrize('message', ['access_denied', 'quota exceeded', 'rate limit', 'binary_missing'])
def test_infrastructure_stops_scheduling_and_explicit_retry_keeps_old_trial(manifests, tmp_path, message):
    path, _, _ = manifests
    calls = []

    async def fail(**kwargs):
        calls.append(kwargs)
        raise RuntimeError(message)

    output = tmp_path / 'output'
    state = asyncio.run(batch.run_batch([path], output, evaluator=fail))
    assert len(calls) == 1
    assert [r['status'] for r in state['jobs']] == ['BLOCKED_INFRASTRUCTURE', 'PENDING']
    assert state['infrastructure_blocker']['game_failure'] is False
    with pytest.raises(ValueError, match='retry-blocked'):
        asyncio.run(batch.run_batch([path], output, resume=True, evaluator=fail))
    state = asyncio.run(batch.run_batch([path], output, resume=True, retry_blocked=True,
                                         evaluator=evaluator([])))
    assert all(r['status'] == 'SUCCESS' for r in state['jobs'])
    assert len(state['jobs'][0]['attempts']) == 2
    assert (output / 'C0/trial-001/failure.json').is_file()


def test_preflight_all_before_dispatch_and_ambiguous_candidates_refused(manifests, tmp_path):
    path, source, _ = manifests
    data = batch.read(path)
    attempt = Path(data['rows'][1]['selected_attempt'])
    (attempt / 'request.json').write_text('{}')
    model = []
    with pytest.raises((KeyError, ValueError)):
        asyncio.run(batch.run_batch([path], tmp_path / 'out', evaluator=evaluator(model)))
    assert model == []
    data['rows'][0]['attempts'].append(copy.deepcopy(data['rows'][0]['attempts'][0]))
    write(path, data)
    with pytest.raises(ValueError, match='exactly one'):
        batch.load_jobs([path])


def test_infra_allows_running_sibling_to_finish_without_starting_next(manifests, tmp_path):
    path, source, _ = manifests
    data = batch.read(path)
    third = copy.deepcopy(data['rows'][0])
    third['parent_id'] = 'C2'
    attempt = tmp_path / 'old/C2'
    request = batch.read(Path(third['selected_attempt']) / 'request.json')
    request['criteria'] = [{'id': 'C2'}]
    request['rubric_specification']['detailed_rubrics']['rubrics'][0]['criterion_id'] = 'C2'
    write(attempt / 'request.json', request)
    third['selected_attempt'] = str(attempt)
    third['attempts'][0].update(source_attempt=str(attempt),
        proof=batch.validate_recovery(attempt, source=source)[1])
    data['rows'][2] = third
    write(path, data)
    called = []

    async def evaluate(**kwargs):
        cid = kwargs['criteria'][0]['id']
        called.append(cid)
        if cid == 'C0':
            await asyncio.sleep(0)
            raise RuntimeError('HTTP 403')
        await asyncio.sleep(.01)
        return [{'criterion_id': cid, 'passed': True}], {'model': 'frozen-model'}

    state = asyncio.run(batch.run_batch([path], tmp_path / 'output', concurrency=2, evaluator=evaluate))
    assert called == ['C0', 'C1']
    assert [r['status'] for r in state['jobs']] == ['BLOCKED_INFRASTRUCTURE', 'SUCCESS', 'PENDING']


def test_infra_does_not_classify_rubric_numbers_as_rate_limit():
    assert batch.infrastructure(RuntimeError('line 429: forbidden operation in generated adapter')) is None


def test_interrupted_resume_requires_explicit_new_trial(manifests, tmp_path):
    path, _, _ = manifests
    output = tmp_path / 'output'
    asyncio.run(batch.run_batch([path], output, evaluator=evaluator([])))
    state = batch.read(output / 'batch.json')
    state['jobs'][0]['status'] = 'RUNNING'
    state['jobs'][0]['attempts'][0]['status'] = 'RUNNING'
    process = subprocess.Popen([sys.executable, '-c', 'pass'], start_new_session=True)
    process.wait()
    write(output / 'C0/trial-001/evidence/attempt-recovery-fake/judgment-process.json',
          {'pid': process.pid, 'process_scope': 'posix_process_group', 'status': 'running'})
    write(output / 'batch.json', state)
    with pytest.raises(ValueError, match='retry-blocked'):
        asyncio.run(batch.run_batch([path], output, resume=True, evaluator=evaluator([])))
    calls = []
    state = asyncio.run(batch.run_batch([path], output, resume=True, retry_blocked=True,
                                      evaluator=evaluator(calls)))
    assert len(calls) == 1
    assert state['jobs'][0]['attempts'][0]['status'] == 'BLOCKED_INTERRUPTED'
    assert (output / 'C0/trial-001/result.json').exists()
    assert (output / 'C0/trial-002/result.json').exists()


def test_interrupted_live_child_refuses_retry_without_killing(manifests, tmp_path):
    path, _, _ = manifests
    output = tmp_path / 'output'
    asyncio.run(batch.run_batch([path], output, evaluator=evaluator([])))
    state = batch.read(output / 'batch.json')
    state['jobs'][0]['status'] = 'RUNNING'
    write(output / 'batch.json', state)
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
    try:
        write(output / 'C0/trial-001/evidence/attempt-recovery-fake/judgment-process.json',
              {'pid': process.pid, 'process_scope': 'posix_process_group', 'status': 'running'})
        calls = []
        with pytest.raises(ValueError, match='still alive'):
            asyncio.run(batch.run_batch([path], output, resume=True, retry_blocked=True,
                                       evaluator=evaluator(calls)))
        assert calls == [] and process.poll() is None
        assert not (output / 'C0/trial-002').exists()
    finally:
        process.terminate()
        process.wait()


def test_unknown_interrupted_identity_fails_closed(tmp_path):
    with pytest.raises(ValueError, match='no new process records'):
        batch.confirm_judges_stopped(tmp_path)
    archived = tmp_path / 'evidence/attempt-recovery-a/recovery-source-judgment-files'
    write(archived / 'judgment-process.json', {'pid': 123})
    write(tmp_path / 'evidence/attempt-recovery-a/build-process.json', {'pid': 123})
    with pytest.raises(ValueError, match='no new process records'):
        batch.confirm_judges_stopped(tmp_path)
    write(tmp_path / 'evidence/attempt-recovery-a/judgment-process.json', {'status': 'starting'})
    with pytest.raises(ValueError, match='cannot confirm judge process identity'):
        batch.confirm_judges_stopped(tmp_path)


def test_ordinary_failure_never_retries_implicitly(manifests, tmp_path):
    path, _, _ = manifests
    calls = []

    async def fail(**kwargs):
        calls.append(kwargs)
        raise RuntimeError('invalid generated judgment')

    output = tmp_path / 'output'
    first = asyncio.run(batch.run_batch([path], output, evaluator=fail))
    second = asyncio.run(batch.run_batch([path], output, resume=True, retry_blocked=True, evaluator=fail))
    assert len(calls) == 2
    assert [r['status'] for r in second['jobs']] == ['FAILED', 'FAILED']
    assert second['jobs'] == first['jobs']


@pytest.mark.parametrize('mutation', ['provider', 'transport', 'unsupported_transport', 'config', 'preset'])
def test_resume_binds_provider_transport_config_and_effective_preset(manifests, tmp_path, monkeypatch, mutation):
    path, _, _ = manifests
    monkeypatch.delenv('ARENA_JUDGE_TRANSPORT', raising=False)
    monkeypatch.delenv('OPENAI_BASE_URL', raising=False)
    monkeypatch.setenv('ARENA_CODEX_BASE_URL', 'https://gateway.example/v1')
    output = tmp_path / 'output'
    state = asyncio.run(batch.run_batch([path], output, evaluator=evaluator([])))
    assert state['identity']['provider']['effective_gateway_url'] == 'https://gateway.example/v1'
    if mutation == 'provider':
        monkeypatch.setenv('ARENA_CODEX_BASE_URL', 'https://other.example/v1')
    elif mutation == 'transport':
        monkeypatch.setenv('ARENA_JUDGE_TRANSPORT', 'codex')
    elif mutation == 'unsupported_transport':
        monkeypatch.setenv('ARENA_JUDGE_TRANSPORT', 'zcode-agent')
    elif mutation == 'config':
        config_copy = tmp_path / 'changed_config.py'
        config_copy.write_text('# changed config bytes')
        monkeypatch.setattr(batch.app_config, '__file__', str(config_copy))
    else:
        presets = copy.deepcopy(batch.app_config.HARNESS_PRESETS)
        presets['codex+gpt-6-astra']['args_template'] = ('exec', '-m', 'different-model')
        monkeypatch.setattr(batch.app_config, 'HARNESS_PRESETS', presets)
    with pytest.raises(ValueError, match='mismatch|only Codex transport'):
        asyncio.run(batch.run_batch([path], output, resume=True, evaluator=evaluator([])))


def test_key_rotation_does_not_change_provider_identity(manifests, tmp_path, monkeypatch):
    path, _, _ = manifests
    output = tmp_path / 'output'
    asyncio.run(batch.run_batch([path], output, evaluator=evaluator([])))
    # Only synthetic keys: the runner never reads or persists authentication keys.
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-new-auth')
    monkeypatch.setenv('CODEX_API_KEY', 'synthetic-new-auth')
    calls = []
    state = asyncio.run(batch.run_batch([path], output, resume=True, evaluator=evaluator(calls)))
    assert calls == []
    assert 'synthetic-new-auth' not in json.dumps(state)


def test_credential_bearing_gateway_url_refused_without_echo(manifests, tmp_path, monkeypatch):
    path, _, _ = manifests
    monkeypatch.setenv('ARENA_CODEX_BASE_URL', 'https://user:synthetic-secret@gateway.example/v1')
    with pytest.raises(ValueError, match='without credentials') as error:
        asyncio.run(batch.run_batch([path], tmp_path / 'output', dry_run=True))
    assert 'synthetic-secret' not in str(error.value)


@pytest.mark.parametrize('live', [True, False])
def test_cleanup_failure_stops_queue_and_retry_requires_stopped_process(manifests, tmp_path, live):
    from app.services.scoring import JudgeUnmeasurable

    path, _, _ = manifests
    process = subprocess.Popen([sys.executable, '-c',
        'import time; time.sleep(30)' if live else 'pass'], start_new_session=True)
    if not live:
        process.wait()
    calls = []

    async def fail(**kwargs):
        calls.append(kwargs)
        write(kwargs['destination'] / 'attempt-recovery-failed/judgment-process.json',
              {'pid': process.pid, 'process_scope': 'posix_process_group', 'status': 'cleanup_failed'})
        raise JudgeUnmeasurable('process_cleanup', 'owned process cleanup failed')

    output = tmp_path / 'output'
    try:
        state = asyncio.run(batch.run_batch([path], output, evaluator=fail))
        assert len(calls) == 1
        assert [r['status'] for r in state['jobs']] == ['BLOCKED_CLEANUP', 'PENDING']
        assert state['infrastructure_blocker']['kind'] == 'process_cleanup'
        if live:
            with pytest.raises(ValueError, match='still alive'):
                asyncio.run(batch.run_batch([path], output, resume=True, retry_blocked=True,
                                           evaluator=evaluator([])))
            assert process.poll() is None
            process.terminate()
            process.wait()
        with pytest.raises(ValueError, match='retry-blocked'):
            asyncio.run(batch.run_batch([path], output, resume=True, evaluator=evaluator([])))
        state = asyncio.run(batch.run_batch([path], output, resume=True, retry_blocked=True,
                                          evaluator=evaluator([])))
        assert all(r['status'] == 'SUCCESS' for r in state['jobs'])
        assert state['jobs'][0]['attempts'][0]['status'] == 'BLOCKED_CLEANUP'
        assert (output / 'C0/trial-001/failure.json').is_file()
        assert (output / 'C0/trial-002/result.json').is_file()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()
