import copy
import hashlib
import json

from app.services.rubric_design.input_audit import audit_run_inputs


def fixture(tmp_path):
    package = tmp_path / 'package'
    source = package / 'builds/one/checkpoints/cp2/game'
    source.mkdir(parents=True)
    archived = {'rounds': [
        {'position': 0, 'prompt': 'Batch root index.html\n\n# Original round request\n\nMove with WASD.'},
        {'position': 1, 'prompt': 'Batch root index.html\n\n# Original round request\n\nAdd light.'}]}
    write_archive(package, archived)
    request = tmp_path / 'request.json'
    request.write_text(json.dumps({'checkpoint': 2, 'task_prompt': 'Add light.',
        'history': [{'checkpoint': 1, 'task_prompt': 'Move with WASD.'}]}))
    return {'id': 'T001/A/CP02', 'task': 'T001', 'model': 'A', 'checkpoint': 2,
            'input': str(request), 'source': str(source)}, package, archived


def write_archive(package, archived):
    text = json.dumps(archived).encode()
    (package / 'rounds-and-scoring.json').write_bytes(text)
    (package / 'manifest.json').write_text(json.dumps({'files': [{
        'path': 'rounds-and-scoring.json', 'sha256': hashlib.sha256(text).hexdigest()}]}))


def test_audit_detects_posthoc_requirement_in_history_and_preserves_wrapper(tmp_path):
    job, package, archived = fixture(tmp_path)
    report = audit_run_inputs([job])
    assert report['counts'] == {'matches': 1}
    assert report['jobs'][0]['comparisons'][0]['wrapper'] == 'Batch root index.html\n\n'
    request = json.loads((tmp_path / 'request.json').read_text())
    request['history'][0]['task_prompt'] += '\nNo ES modules.'
    (tmp_path / 'request.json').write_text(json.dumps(request))
    report = audit_run_inputs([job])
    row = report['jobs'][0]
    assert row['status'] == 'differs'
    assert row['comparisons'][-1]['matches'] is True
    assert '+No ES modules.' in row['comparisons'][0]['diff']
    assert row['wire_prompt_verified'] is False
    assert report['formal_ranking_ready'] is False


def test_operator_suffix_is_not_discarded_and_cohorts_keep_different_conditions(tmp_path):
    job, package, archived = fixture(tmp_path)
    other = copy.deepcopy(job)
    other.update(id='T001/B/CP02', model='B')
    first = audit_run_inputs([job])['jobs'][0]
    archived['rounds'][1]['prompt'] += '\n\n# Operator delivery contract\nMust use file://.'
    write_archive(package, archived)
    report = audit_run_inputs([other])
    row = report['jobs'][0]
    assert row['status'] == 'differs'
    assert '-Must use file://.' in row['comparisons'][-1]['diff']
    assert row['comparisons'][-1]['archived_request_sha256'] != first['comparisons'][-1]['archived_request_sha256']


def test_tampered_archive_and_stale_registered_input_are_unverified(tmp_path):
    job, package, archived = fixture(tmp_path)
    path = package / 'rounds-and-scoring.json'
    path.write_text(path.read_text() + ' ')
    report = audit_run_inputs([job])
    assert report['counts'] == {'unverified': 1}
    assert 'hash mismatch' in report['jobs'][0]['issues'][0]
    write_archive(package, archived)
    job['input_sha256'] = '0' * 64
    report = audit_run_inputs([job])
    assert report['jobs'][0]['issues'] == ['registered scoring request changed']


def test_staged_input_requires_explicit_package_and_missing_round_is_not_a_match(tmp_path):
    job, package, archived = fixture(tmp_path)
    job['source'] = str(tmp_path / 'staged/game')
    assert audit_run_inputs([job])['counts'] == {'unverified': 1}
    job['package_root'] = str(package)
    assert audit_run_inputs([job])['counts'] == {'matches': 1}
    archived['rounds'].pop(0)
    write_archive(package, archived)
    report = audit_run_inputs([job])
    assert report['jobs'][0]['issues'] == ['archived round 1 is missing']


def test_prompt_archive_export_checks_both_export_and_run_hashes(tmp_path):
    job, package, _ = fixture(tmp_path)
    (package / 'rounds-and-scoring.json').unlink()
    (package / 'artifacts').mkdir()
    inventory, prompts = [], []
    for cp, text in [(1, 'Move with WASD.'), (2, 'Add light.')]:
        path = f'artifacts/round{cp:02d}_prompt.md'
        (package / path).write_text(text)
        digest = hashlib.sha256(text.encode()).hexdigest()
        inventory.append({'path': path, 'sha256': digest})
        prompts.append({'round': cp, 'sha256': digest})
    run = package / 'run-manifest.json'
    run.write_text(json.dumps({'inputs': {'task-name': {'prompts': prompts}}}))
    inventory.append({'path': run.name, 'sha256': hashlib.sha256(run.read_bytes()).hexdigest()})
    (package / 'export-manifest.json').write_text(json.dumps({'task': 'task-name', 'files': inventory}))
    job['package_root'] = str(package)
    report = audit_run_inputs([job])
    assert report['counts'] == {'matches': 1}
    assert len(report['jobs'][0]['archived_prompt_files']) == 3
    (package / 'artifacts/round01_prompt.md').write_text('Changed archived requirement')
    assert audit_run_inputs([job])['counts'] == {'unverified': 1}
