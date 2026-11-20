"""Unit tests for the v2 manifest-binding resolver and batch auto-discovery.

The heavy end-to-end parity check lives in test_compat_v1_v2.py; these tests
exercise the new engine primitives on synthetic trees (no network, no APIs).
"""
import hashlib
import json
import os
import select
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


LEGACY_REPORT = b'{ "schema": "hardbench37-goal-progress/v1" }\n'


@pytest.fixture(autouse=True)
def _load_audit(audit_module):
    global v2
    v2 = audit_module


# --------------------------------------------------------------- resolver


def _write_manifest(path, tasks):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'policy': {'harness': 'x+judge'}, 'tasks': tasks}))


def _write_frozen(output, manifest_path):
    output.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    (output / 'frozen-batch.json').write_text(json.dumps({'manifest_sha256': digest}))


def _write_progress(output, finished_at='2026-11-20T00:00:00+00:00', *,
                    parent_id='C1#1', parent_status='COMPLETED'):
    (output / 'progress.json').write_text(json.dumps({
        'status': 'FINISHED', 'finished_at': finished_at, 'started_at': finished_at,
        'tasks': {'T001': {'parents': [{
            'parent_id': parent_id, 'status': parent_status,
            'planned_slots': 1, 'completed_slots': 1,
        }]}},
    }))


def _write_approval(output, manifest):
    adjudication = output / 'adjudication.json'
    adjudication.write_text(json.dumps({
        'schema': v2.ADJUDICATION_SCHEMA, 'dry_run': False, 'batch_id': 'test-batch',
        'decision': {'mode': 'AUTO', 'verdict': 'COMPLETE'},
        'facts': {'run_output': str(output), 'launch_mode': 'REAL',
                  'launch_terminal': 'COMPLETED_NO_RELAUNCH',
                  'all_parents_slots_completed': True, 'config_verify': 'PASS'},
    }))
    config = output / 'config-report.json'
    config.write_text(json.dumps({
        'stats': {'schema': 'config-verifier-report/v1', 'warn_new': 0},
        'workspaces': [{'workspace_root': str(output)}],
    }))
    guard = output / 'launch-state.json'
    guard.write_text(json.dumps({
        'schema': 'hardbench37-launcher-guard-state/v1', 'status': 'COMPLETED_NO_RELAUNCH',
        'first_failure': None,
    }))
    receipt = {'schema': v2.APPROVAL_SCHEMA, 'output': str(output), 'batch_id': 'test-batch'}
    for field, path in (
            ('manifest', manifest), ('adjudication', adjudication),
            ('config_report', config), ('guard_state', guard),
            ('progress', output / 'progress.json'), ('frozen_batch', output / 'frozen-batch.json')):
        if field not in ('progress', 'frozen_batch'):
            receipt[field] = str(path)
        receipt[f'{field}_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    approval_path = output / v2.APPROVAL_NAME
    approval_path.write_text(json.dumps(receipt))
    return approval_path


def _write_launch_metadata(approval, *, mode='fresh', preauthorized=False):
    receipt = v2.read(approval)
    output = approval.parent
    profile = output.with_name(f'prep-{output.name}') / 'profile.json'
    profile.parent.mkdir()
    guard = Path(receipt['guard_state'])
    guard_doc = v2.read(guard)
    guard = guard.rename(profile.with_name('launch-state.json'))
    guard_doc.update(identity_policy=mode, extension_id=output.name)
    guard.write_text(json.dumps(guard_doc))
    profile_doc = {
        'schema': 'hardbench37-launcher-profile/v1', 'output_name': output.name,
        'identity': {'policy_mode': mode,
                     'manifest': Path(receipt['manifest']).relative_to(output.parent).as_posix()},
        'extension_id': output.name,
    }
    if preauthorized:
        profile_doc['continuation'] = {'origin_preauthorized': True}
    profile.write_text(json.dumps(profile_doc))
    profile_sha = hashlib.sha256(profile.read_bytes()).hexdigest()
    acceptance = profile.with_name('main-acceptance.json')
    acceptance.write_text(json.dumps({
        'schema': 'hardbench37-launcher-main-acceptance/v1', 'accepted': True,
        'accepted_by': 'ORIGIN_PREAUTHORIZATION' if preauthorized else 'MAIN',
        'extension_id': output.name, 'identity_policy': mode,
        'formal_output': str(output), 'profile_sha256': profile_sha,
        'manifest': receipt['manifest'], 'manifest_sha256': receipt['manifest_sha256'],
    }))
    receipt.update(guard_state=str(guard), guard_state_sha256=hashlib.sha256(guard.read_bytes()).hexdigest(),
                   launch_profile=str(profile), launch_profile_sha256=profile_sha,
                   launch_acceptance_sha256=hashlib.sha256(acceptance.read_bytes()).hexdigest())
    approval.write_text(json.dumps(receipt))
    return receipt


def _bind_evidence(approval):
    output = approval.parent
    receipt = v2.read(approval)
    if 'launch_profile' not in receipt:
        receipt = _write_launch_metadata(approval)
    receipt['evidence_sha256'] = {
        path.relative_to(output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(output.rglob('*'))
        if path.is_file() and path != approval and path.name != '.evaluation.lock'
    }
    approval.write_text(json.dumps(receipt))
    return receipt


class TestResolveManifest:
    def test_sha_binding_prefers_content_address(self, tmp_path):
        manifest = tmp_path / 'manifest-new-batch-v2.json'
        _write_manifest(manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                    'specification': {'path': 'specifications/T001.json'}}])
        # a differently named copy with identical content must be interchangeable
        twin = tmp_path / 'preparation-x' / 'manifest-copy.json'
        twin.parent.mkdir()
        twin.write_bytes(manifest.read_bytes())
        output = tmp_path / 'output-new-batch-v1'
        _write_frozen(output, manifest)
        index = {hashlib.sha256(manifest.read_bytes()).hexdigest(): [manifest, twin]}
        original = v2.MANIFEST_INDEX
        v2.MANIFEST_INDEX = index
        try:
            assert v2.resolve_manifest(output) == manifest  # shallowest deterministic hit
        finally:
            v2.MANIFEST_INDEX = original

    def test_sibling_manifest_binding(self, tmp_path):
        manifest = tmp_path / 'manifest.json'
        _write_manifest(manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                    'specification': {'path': 'specifications/T001.json'}}])
        output = tmp_path / 'output'
        _write_frozen(output, manifest)
        original = v2.MANIFEST_INDEX
        v2.MANIFEST_INDEX = {}
        try:
            assert v2.resolve_manifest(output) == manifest
        finally:
            v2.MANIFEST_INDEX = original

    def test_name_convention_fallback_without_frozen(self, tmp_path, monkeypatch):
        root = tmp_path / 'root'
        root.mkdir()
        manifest = root / 'manifest-shard-03.json'
        _write_manifest(manifest, [{'id': 'T003', 'parent_ids': ['C1#1'],
                                    'specification': {'path': 'specifications/T003.json'}}])
        output = root / 'output-shard-03-v7'
        output.mkdir()
        monkeypatch.setattr(v2, 'MANIFEST_INDEX', {})
        monkeypatch.setattr(v2, 'ROOT', root)
        assert v2.resolve_manifest(output) == manifest

    def test_unresolvable_raises_with_context(self, tmp_path, monkeypatch):
        root = tmp_path / 'root'
        root.mkdir()
        output = root / 'output-ghost-v1'
        output.mkdir()
        monkeypatch.setattr(v2, 'MANIFEST_INDEX', {})
        monkeypatch.setattr(v2, 'ROOT', root)
        with pytest.raises(ValueError, match='No manifest binding discovered'):
            v2.resolve_manifest(output)


# --------------------------------------------------------------- discovery


def _mini_plan():
    return {
        'schema': v2.LAYER_PLAN_SCHEMA,
        'root': '/synthetic',
        'layers': [{'name': 'continuation', 'kind': 'continuation', 'outputs': []}],
        'extra_roots': [],
    }


class TestDiscoveryClassification:
    @pytest.fixture()
    def synthetic(self, tmp_path, monkeypatch):
        root = tmp_path / 'evalroot'
        root.mkdir()
        cutoff = '2026-11-18T00:00:00+00:00'
        # known batch (referenced by the plan)
        known_manifest = root / 'manifest-known-v1.json'
        _write_manifest(known_manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                          'specification': {'path': 'specifications/T001.json'}}])
        known = root / 'output-known-v1'
        _write_frozen(known, known_manifest)
        _write_progress(known, '2026-11-19T00:00:00+00:00')  # plan-known, no receipt required
        # unknown post-cutoff batch (new work -> eligible)
        new_manifest = root / 'manifest-new-v9.json'
        _write_manifest(new_manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                        'specification': {'path': 'specifications/T001.json'}}])
        new_batch = root / 'output-new-v9'
        _write_frozen(new_batch, new_manifest)
        _write_progress(new_batch, '2026-11-19T12:00:00+00:00')
        _bind_evidence(_write_approval(new_batch, new_manifest))
        # unknown pre-cutoff batch (superseded history -> legacy)
        old_manifest = root / 'manifest-old-v2.json'
        _write_manifest(old_manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                        'specification': {'path': 'specifications/T001.json'}}])
        old_batch = root / 'output-old-v2'
        _write_frozen(old_batch, old_manifest)
        _write_progress(old_batch, '2026-11-10T00:00:00+00:00', parent_status='ERROR')
        # progress-only dir without frozen-batch.json (fixture-like -> legacy)
        (root / 'output-fixture-v1').mkdir()
        _write_progress(root / 'output-fixture-v1', '2026-11-19T00:00:00+00:00')
        # non-batch directory that must not be scanned at all
        (root / 'specifications').mkdir()

        plan = _mini_plan()
        monkeypatch.setattr(v2, 'ROOT', root)
        monkeypatch.setattr(v2, 'PLAN', plan)
        monkeypatch.setattr(v2, 'NEW_BATCH_CUTOFF', cutoff)
        monkeypatch.setattr(v2, 'PLAN_KNOWN_OUTPUTS', {known})
        monkeypatch.setattr(v2, 'MANIFEST_INDEX', {
            hashlib.sha256(new_manifest.read_bytes()).hexdigest(): [new_manifest],
            hashlib.sha256(old_manifest.read_bytes()).hexdigest(): [old_manifest],
        })
        return root

    def test_classification_split(self, synthetic):
        result = v2.discover_unknown_batches()
        # the fixture dir without frozen-batch.json is never even discovered
        assert result['scanned'] == 3
        assert result['known_count'] == 1
        eligible = [output for output, _ in result['eligible']]
        assert eligible == [synthetic / 'output-new-v9']
        legacy = {entry['output']: entry for entry in result['legacy']}
        assert set(legacy) == {'output-old-v2'}  # top-level labels are bare names
        assert legacy['output-old-v2']['classification'] == 'pre_cutoff_superseded'
        assert legacy['output-old-v2']['parent_status_counts'] == {'ERROR': 1}

    def test_eligible_order_is_chronological_across_offsets(self, synthetic):
        second_manifest = synthetic / 'custom-manifest.json'
        _write_manifest(second_manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                           'specification': {'path': 'specifications/T001.json'}}])
        second = synthetic / 'run-output'  # launcher output name need not start with "output-"
        _write_frozen(second, second_manifest)
        _write_progress(second, '2026-11-19T16:00:00+07:00')
        _bind_evidence(_write_approval(second, second_manifest))
        result = v2.discover_unknown_batches()
        # chronological application order: v10 finished 09:00 before v9's 12:00
        assert [output.name for output, _ in result['eligible']] == ['run-output', 'output-new-v9']

    def test_missing_approval_is_report_only(self, synthetic):
        broken = synthetic / 'output-broken-v3'
        broken.mkdir()
        (broken / 'frozen-batch.json').write_text(json.dumps({'manifest_sha256': '0' * 64}))
        _write_progress(broken, '2026-11-19T20:00:00+00:00')
        result = v2.discover_unknown_batches()
        entry = next(e for e in result['legacy'] if e['output'] == 'output-broken-v3')
        assert entry['classification'] == 'publication_not_approved'
        assert 'binding_error' in entry

    @pytest.mark.parametrize(('status', 'finished_at', 'classification'), [
        ('RUNNING', None, 'not_finished'),
        ('PAUSED', '2026-11-19T12:00:00+00:00', 'not_finished'),
        ('FINISHED', None, 'invalid_finished_at'),
        ('FINISHED', '', 'invalid_finished_at'),
        ('FINISHED', 'not-a-date', 'invalid_finished_at'),
        ('FINISHED', '2026-11-19T12:00:00', 'invalid_finished_at'),
    ])
    def test_requires_terminal_finish_even_if_receipt_matches(self, synthetic, status, finished_at, classification):
        output = synthetic / 'output-new-v9'
        (output / 'progress.json').write_text(json.dumps({
            'status': status, 'started_at': '2026-11-19T00:00:00+00:00', 'finished_at': finished_at,
        }))
        _write_approval(output, synthetic / 'manifest-new-v9.json')
        result = v2.discover_unknown_batches()
        assert result['eligible'] == []
        entry = next(e for e in result['legacy'] if e['output'] == output.name)
        assert entry['classification'] == classification

    @pytest.mark.parametrize('field', [
        'manifest', 'frozen_batch', 'progress', 'adjudication', 'config_report', 'guard_state',
    ])
    def test_changed_artifacts_invalidate_approval(self, synthetic, field):
        output = synthetic / 'output-new-v9'
        receipt = v2.read(output / v2.APPROVAL_NAME)
        overrides = {'frozen_batch': output / 'frozen-batch.json', 'progress': output / 'progress.json'}
        path = overrides[field] if field in overrides else Path(receipt[field])
        path.write_bytes(path.read_bytes() + b'\n')
        result = v2.discover_unknown_batches()
        assert result['eligible'] == []
        entry = next(e for e in result['legacy'] if e['output'] == output.name)
        assert field + '_sha256' in entry['binding_error']

    @pytest.mark.parametrize(('field', 'updates'), [
        ('adjudication', {'dry_run': True}),
        ('adjudication', {'batch_id': 'different-batch'}),
        ('adjudication', {'decision': {'mode': 'NEEDS_HUMAN', 'verdict': None}}),
        ('facts', {'run_output': '/another-output'}),
        ('facts', {'config_verify': 'WARN'}),
        ('facts', {'all_parents_slots_completed': False}),
        ('guard_state', {'status': 'PARTIAL_COMPLETED_WITH_FAILURES'}),
        ('guard_state', {'simulated': True}),
        ('config_report', {'stats': {'schema': 'config-verifier-report/v1', 'warn_new': 1}}),
        ('config_report', {'workspaces': [{'workspace_root': '/another-output'}]}),
        ('frozen_batch', {'manifest_sha256': '0' * 64}),
        ('progress', {'tasks': {}}),
        ('progress', {'tasks': {'T001': {'parents': [
            {'parent_id': 'C1#1', 'status': 'NEEDS_RETRY',
             'planned_slots': 2, 'completed_slots': 1},
        ]}}}),
        ('receipt', {'output': '/another-output'}),
    ])
    def test_rejects_mismatched_or_unapproved_facts_despite_valid_hashes(self, synthetic, field, updates):
        output = synthetic / 'output-new-v9'
        receipt_path = output / v2.APPROVAL_NAME
        receipt = v2.read(receipt_path)
        if field == 'receipt':
            receipt.update(updates)
        else:
            in_facts = field == 'facts'
            if in_facts:
                field = 'adjudication'
            implicit = {'frozen_batch': output / 'frozen-batch.json',
                        'progress': output / 'progress.json'}
            path = implicit[field] if field in implicit else Path(receipt[field])
            document = v2.read(path)
            (document['facts'] if in_facts else document).update(updates)
            path.write_text(json.dumps(document))
            receipt[field + '_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
        receipt_path.write_text(json.dumps(receipt))
        _bind_evidence(receipt_path)
        result = v2.discover_unknown_batches()
        assert result['eligible'] == []
        assert next(e for e in result['legacy'] if e['output'] == output.name)[
            'classification'] == 'publication_not_approved'


def _continuation_fixture(root, *, fail_last=False, parents=('C1#1', 'C1#2')):
    output = root / 'run-output'
    manifest = root / 'manifest-new.json'
    keys = [('T001', parent) for parent in parents]
    task = {'id': 'T001', 'parent_ids': list(parents), 'specification': 'specifications/T001.json'}
    _write_manifest(manifest, [task])
    _write_frozen(output, manifest)
    frozen = {**v2.read(output / 'frozen-batch.json'),
              'sources': {'T001': 'source-sha'}, 'specifications': {'T001': 'spec-sha'}}
    (output / 'frozen-batch.json').write_text(json.dumps(frozen))
    old = root / 'old'
    _write_frozen(old, manifest)
    (old / 'frozen-batch.json').write_text(json.dumps(frozen))
    current = {}
    rows = []
    for key in keys:
        task_id, parent = key
        current[key] = {'status': 'ERROR', 'output': str(old), 'judge': 'judge',
                        'specification': task['specification']}
        rows.append({'parent_id': parent, 'status': 'COMPLETED', 'planned_slots': 2, 'completed_slots': 2})
        work = output / task_id / parent
        (work / 'slots').mkdir(parents=True)
        binding = {'batch': frozen, 'task': task, 'parent_id': parent}
        if fail_last and key == keys[-1]:
            binding['parent_id'] = keys[0][1]
        (work / 'frozen-parent.json').write_text(json.dumps(binding))
        (work / 'plan.json').write_text(json.dumps({
            'scenarios': [{'atomic_checks': [{'atom_id': 'A1', 'case_id': 'case-1'}]}],
        }))
        for repeat in (1, 2):
            call = f'{parent}-r{repeat}'
            invocation = work / 'invocations' / call
            invocation.mkdir(parents=True)
            process = {'model': 'judge', 'status': 'completed', 'invocation_id': call,
                       'invocation': f'invocations/{call}'}
            process_path = work / f'{call}-process.json'
            process_path.write_text(json.dumps(process))
            (invocation / 'process.json').write_text(json.dumps(process))
            (invocation / 'host-validation.json').write_text('{"valid": true}')
            (work / 'slots' / f'{call}.json').write_text(json.dumps({
                'atom_id': 'A1', 'case_id': 'case-1', 'repeat': repeat, 'judgment_completed': True,
                'verdict': 'PASS', 'process': process_path.name,
            }))
    (output / 'progress.json').write_text(json.dumps({
        'status': 'FINISHED', 'finished_at': '2026-11-20T00:00:00Z', 'tasks': {'T001': {'parents': rows}},
    }))
    return output, manifest, current


def _write_native_vote(work, repeat, envelope):
    call = f'{work.name}-r{repeat}'
    invocation = work / 'invocations' / call
    process_path = work / f'{call}-process.json'
    slot_path = work / 'slots' / f'{call}.json'
    slot = {**v2.read(slot_path), 'scenario_id': 'scene', 'judgment': f'{call}-parsed.json'}
    check = {'atom_id': slot['atom_id'], 'case_id': slot['case_id'], 'status': slot['verdict']}
    parsed = {'valid': True, 'scenarios': [{'id': 'scene', 'checks': [check]}]}
    answer = json.dumps(parsed)
    provider = {'model': 'judge', 'choices': [{'message': {'content': answer}}], **envelope}
    wire = json.dumps(provider).encode()
    request = b'{"model": "judge"}'
    process = {**v2.read(process_path), 'schema': 'judge-invocation/v1', 'actual_model': 'judge',
               'endpoint_sha256': hashlib.sha256(b'endpoint').hexdigest(),
               'request_sha256': hashlib.sha256(request).hexdigest(),
               'response_sha256': hashlib.sha256(wire).hexdigest(),
               'answer_sha256': hashlib.sha256(answer.encode()).hexdigest()}
    for path, value in ((process_path, process), (invocation / 'process.json', process),
                        (invocation / 'api-response.json', provider),
                        (invocation / 'parsed.json', parsed), (work / slot['judgment'], parsed),
                        (invocation / 'host-validation.json', {'valid': True, 'normalized': check}),
                        (slot_path, slot)):
        path.write_text(json.dumps(value))
    (invocation / 'request.json').write_bytes(request)
    (invocation / 'response-wire.bin').write_bytes(wire)
    (invocation / 'raw-response.txt').write_bytes(answer.encode())


@pytest.fixture()
def publication_root(tmp_path, monkeypatch):
    monkeypatch.setattr(v2, 'ROOT', tmp_path)
    monkeypatch.setattr(v2, 'PLAN', _mini_plan())
    monkeypatch.setattr(v2, 'PLAN_KNOWN_OUTPUTS', set())
    monkeypatch.setattr(v2, 'REGISTERED_RESOURCE_OUTPUTS', ())
    monkeypatch.setattr(v2, 'CONTINUATION_OUTPUTS', {})
    return tmp_path


@pytest.mark.parametrize('outcome', ['reused', 'cross-parent', 'distinct', 'missing', 'null', 'empty'])
def test_publication_provider_response_independence(publication_root, monkeypatch, outcome):
    output, manifest, current = _continuation_fixture(publication_root)
    before = dict(current)
    parser = Path(__file__).resolve().parents[3] / 'app/services/model_json_envelope.py'
    monkeypatch.setattr(v2, 'CONTINUATION_JSON_PARSER', parser)
    envelopes = {
        'reused': [{'id': 'reply-3'}, {'id': 'reply-3'}],
        'cross-parent': [{'id': 'reply-1'}, {'id': 'reply-4'}],
        'distinct': [{'id': 'reply-3'}, {'id': 'reply-4'}],
        'missing': [{}, {}],
        'null': [{'id': None}, {'id': None}],
        'empty': [{'id': ''}, {'id': 'reply-4'}],
    }[outcome]
    for parent, replies in (('C1#1', [{'id': 'reply-1'}, {'id': 'reply-2'}]), ('C1#2', envelopes)):
        work = output / 'T001' / parent
        plan_path = work / 'plan.json'
        plan = v2.read(plan_path)
        plan['scenarios'][0]['id'] = 'scene'
        plan_path.write_text(json.dumps(plan))
        for repeat, envelope in enumerate(replies, 1):
            _write_native_vote(work, repeat, envelope)
    _bind_evidence(_write_approval(output, manifest))
    discovery = v2.discover_unknown_batches()
    with v2._publication_reads(discovery):
        if outcome in {'reused', 'cross-parent', 'empty'}:
            error = 'invalid provider response identity' if outcome == 'empty' else 'reused provider response'
            with pytest.raises(ValueError, match=f'Required batch failed continuation validation:.*{error}'):
                v2._apply_discovered_batches(current, set(before), discovery, output)
            assert current == before
        else:
            published, _, attempts, errors = v2._apply_discovered_batches(current, set(before), discovery, output)
            assert published == [(output, manifest)]
            assert len(attempts) == len(before) and all(item['selected'] for item in attempts)
            assert not errors


@pytest.mark.parametrize('launch_metadata', [False, True])
def test_fresh_batch_requires_evidence_map(publication_root, launch_metadata):
    output, manifest, _ = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    if launch_metadata:
        _write_launch_metadata(approval)

    discovery = v2.discover_unknown_batches()
    assert not discovery['eligible']
    assert discovery['legacy'][0]['classification'] == 'publication_not_approved'
    assert 'evidence_sha256' in discovery['legacy'][0]['binding_error']


@pytest.mark.parametrize('change', ['added', 'removed', 'content', 'symlink', 'fifo',
                                    'outside', 'noncanonical', 'digest', 'excluded', 'duplicate'])
def test_approval_requires_exact_regular_evidence(publication_root, change):
    output, manifest, _ = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    receipt = _bind_evidence(approval)
    assert v2.discover_unknown_batches()['eligible'] == [(output, manifest)]
    target = output / 'T001/C1#1/slots/C1#1-r1.json'
    if change == 'added':
        (output / 'new-file.json').write_text('{}')
    elif change == 'removed':
        target.unlink()
    elif change == 'content':
        target.write_bytes(target.read_bytes() + b'\n')
    elif change == 'symlink':
        original = publication_root / 'saved-slot.json'
        target.rename(original)
        target.symlink_to(original)
    elif change == 'fifo':
        os.mkfifo(output / 'pipe')
    elif change == 'duplicate':
        approval.write_text(approval.read_text().replace(
            '"evidence_sha256":', '"evidence_sha256": {}, "evidence_sha256":', 1))
    else:
        entries = receipt['evidence_sha256']
        key = {'outside': '../outside.json', 'noncanonical': './progress.json',
               'digest': 'progress.json', 'excluded': '.evaluation.lock'}[change]
        entries[key] = 'bad digest' if change == 'digest' else 'a' * 64
        approval.write_text(json.dumps(receipt))
    discovery = v2.discover_unknown_batches()
    assert not discovery['eligible']
    rejected = next(row for row in discovery['legacy'] if row['output'] == output.name)
    assert rejected['classification'] == 'publication_not_approved'
    assert any(word in rejected['binding_error'].lower() for word in ('evidence', 'regular', 'duplicate'))


@pytest.mark.parametrize('preauthorized', [False, True])
def test_continuation_requires_evidence_and_binds_launch_profile(publication_root, preauthorized):
    output, manifest, _ = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    receipt = _write_launch_metadata(approval, mode='frozen-continuation', preauthorized=preauthorized)
    profile = Path(receipt['launch_profile'])
    acceptance = profile.with_name('main-acceptance.json')
    discovery = v2.discover_unknown_batches()
    assert not discovery['eligible']
    assert 'requires approval evidence_sha256' in discovery['legacy'][0]['binding_error']

    _bind_evidence(approval)
    # Evaluation locks are not evidence, even beneath the batch root.
    (output / '.evaluation.lock').touch()
    (output / 'T001/C1#1/.evaluation.lock').write_text('lock changed')
    assert v2.discover_unknown_batches()['eligible'] == [(output, manifest)]
    before = profile.read_bytes()
    profile.write_bytes(before + b'\n')
    assert 'launch_profile_sha256' in v2.discover_unknown_batches()['legacy'][0]['binding_error']
    profile.write_bytes(before)
    acceptance.write_bytes(acceptance.read_bytes() + b'\n')
    assert 'launch_acceptance_sha256' in v2.discover_unknown_batches()['legacy'][0]['binding_error']


@pytest.mark.parametrize('missing', [('launch_profile',), ('launch_profile_sha256',),
                                     ('launch_acceptance_sha256',),
                                     ('launch_profile', 'launch_profile_sha256', 'launch_acceptance_sha256')])
def test_evidence_requires_launch_metadata(publication_root, missing):
    output, manifest, _ = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    receipt = _bind_evidence(approval)
    for field in missing:
        del receipt[field]
    approval.write_text(json.dumps(receipt))
    discovery = v2.discover_unknown_batches()
    assert not discovery['eligible']
    assert missing[0] in discovery['legacy'][0]['binding_error']


@pytest.mark.parametrize('field', ['profile_sha256', 'formal_output', 'manifest', 'manifest_sha256',
                                   'accepted', 'accepted_by'])
def test_evidence_requires_acceptance_for_same_launch(publication_root, field):
    output, manifest, _ = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    receipt = _bind_evidence(approval)
    acceptance = Path(receipt['launch_profile']).with_name('main-acceptance.json')
    document = v2.read(acceptance)
    document[field] = 'wrong launch'
    acceptance.write_text(json.dumps(document))
    receipt['launch_acceptance_sha256'] = hashlib.sha256(acceptance.read_bytes()).hexdigest()
    approval.write_text(json.dumps(receipt))
    discovery = v2.discover_unknown_batches()
    assert not discovery['eligible']
    assert field in discovery['legacy'][0]['binding_error']


def test_fresh_batch_requires_main_acceptance(publication_root):
    output, manifest, _ = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    _write_launch_metadata(approval, preauthorized=True)
    _bind_evidence(approval)

    discovery = v2.discover_unknown_batches()
    assert not discovery['eligible']
    assert 'accepted_by' in discovery['legacy'][0]['binding_error']


def test_evidence_requires_profile_in_guard_directory(publication_root):
    output, manifest, _ = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    receipt = _bind_evidence(approval)
    original = Path(receipt['launch_profile'])
    alternate = publication_root / 'another-profile' / original.name
    alternate.parent.mkdir()
    for path in (original, original.with_name('main-acceptance.json')):
        (alternate.parent / path.name).write_bytes(path.read_bytes())
    receipt['launch_profile'] = str(alternate)
    approval.write_text(json.dumps(receipt))
    discovery = v2.discover_unknown_batches()
    assert not discovery['eligible']
    assert 'launch_profile' in discovery['legacy'][0]['binding_error']


@pytest.mark.parametrize('changed', ['launch_profile', 'launch_acceptance', 'approval'])
def test_final_recheck_detects_receipt_change_during_evidence_scan(publication_root, monkeypatch, changed):
    output, manifest, _ = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    receipt = _bind_evidence(approval)
    discovery = v2.discover_unknown_batches()
    assert discovery['eligible'] == [(output, manifest)]
    profile = Path(receipt['launch_profile'])
    target = {'approval': approval, 'launch_profile': profile,
              'launch_acceptance': profile.with_name('main-acceptance.json')}[changed]
    original = v2._verify_evidence

    def after_scan(*args):
        original(*args)
        target.write_bytes(target.read_bytes() + b'\n')

    monkeypatch.setattr(v2, '_verify_evidence', after_scan)
    with pytest.raises(ValueError, match=f'{changed} changed during evidence verification'):
        v2._recheck_publication(discovery, discovery['eligible'])


@pytest.mark.parametrize('change', ['verdict', 'removed', 'process', 'manifest'])
def test_metrics_read_approved_bytes_after_vote_validation(publication_root, change):
    output, manifest, current = _continuation_fixture(publication_root)
    _bind_evidence(_write_approval(output, manifest))
    discovery = v2.discover_unknown_batches()
    with v2._publication_reads(discovery):
        published, *_ = v2._apply_discovered_batches(current, set(current), discovery, output)
        assert v2.pair_metrics(current)['agreement_rate'] == 1.0
        work = output / 'T001/C1#1'
        target = (manifest if change == 'manifest' else
                  next((work / 'invocations').glob('*/process.json')) if change == 'process' else
                  work / 'slots/C1#1-r1.json')
        original = target.read_bytes()
        if change == 'removed':
            target.unlink()
        else:
            updated = v2.read(target)
            updated.update({'verdict': 'FAIL'} if change == 'verdict'
                           else {'changed': True})
            target.write_text(json.dumps(updated))
        try:
            with pytest.raises(v2.PublicationEvidenceChanged, match='[Pp]ublication evidence'):
                if change == 'process':
                    v2.resource_metrics([output])
                elif change == 'manifest':
                    v2.collect(output, manifest)
                else:
                    v2.pair_metrics(current)
        finally:
            target.write_bytes(original)
        # Even a change restored before the final scan cannot affect metrics.
        v2._recheck_publication(discovery, published)
    assert v2._AUDIT_EVIDENCE.get() is None


@pytest.mark.parametrize('change, error', [
    ('added', 'Approval evidence file set changed'), ('removed', 'Approval evidence file set changed'),
    ('slot', 'Approval evidence content changed'), ('profile', 'launch_profile_sha256'),
    ('acceptance', 'launch_acceptance_sha256'), ('approval', 'Publication approval changed'),
])
def test_rechecks_evidence_after_staging_before_official_replace(publication_root, monkeypatch, change, error):
    output, manifest, current = _continuation_fixture(publication_root)
    approval = _write_approval(output, manifest)
    receipt = _bind_evidence(approval)
    discovery = v2.discover_unknown_batches()
    official = publication_root / v2.GOAL_PROGRESS_NAME
    official.write_bytes(LEGACY_REPORT)
    real_fsync = v2.os.fsync
    target = output / 'T001/C1#1/slots/C1#1-r1.json'

    def after_staged(fd):
        real_fsync(fd)
        if not list(publication_root.glob('.goal-progress-*.tmp')):
            return  # History snapshots are staged in their own directory.
        if change == 'added':
            (target.parent / 'unexpected.json').write_text('{}')
        elif change == 'removed':
            target.unlink()
        else:
            profile = Path(receipt['launch_profile'])
            changed = {'slot': target, 'profile': profile, 'approval': approval,
                       'acceptance': profile.with_name('main-acceptance.json')}[change]
            changed.write_bytes(changed.read_bytes() + b'\n')

    with v2._publication_reads(discovery):
        published, *_ = v2._apply_discovered_batches(current, set(current), discovery, output)
        metrics = v2.pair_metrics(current)
        monkeypatch.setattr(v2.os, 'fsync', after_staged)
        with pytest.raises(ValueError, match=error):
            v2.write_goal_progress({'judgment_pair_metrics': metrics}, official, official=True,
                                   before_replace=lambda: v2._recheck_publication(discovery, published))
    assert official.read_bytes() == LEGACY_REPORT
    assert not list(publication_root.glob('.goal-progress-*.tmp'))
    assert not (publication_root / v2.GOAL_PROGRESS_HISTORY).exists()


def test_diagnostic_partial_is_batch_only_and_nonpublishing(publication_root, monkeypatch, capsys):
    root = publication_root
    output, manifest, _ = _continuation_fixture(root)
    progress = v2.read(output / 'progress.json')
    progress.update(status='FINISHED', stop_reason='partial launcher outcome')
    progress['tasks']['T001']['parents'][-1]['status'] = 'NEEDS_RETRY'
    (output / 'progress.json').write_text(json.dumps(progress))
    sibling = root / 'output-unrelated'
    _write_frozen(sibling, manifest)
    (sibling / 'progress.json').write_text('not-json')
    official = root / v2.GOAL_PROGRESS_NAME
    official.write_text('previous official data')
    report = root / 'diagnostic.json'
    monkeypatch.setattr(v2, 'MANIFEST_INDEX', {})
    monkeypatch.setattr(sys, 'argv', ['audit', '--diagnostic-batch', str(output),
                                  '--diagnostic-manifest', str(manifest), '--output', str(report)])
    v2.cli()
    payload = v2.read(report)
    assert payload['audit_engine']['mode'] == 'diagnostic'
    assert payload['resource_outputs'] == [str(output)]
    assert [row['status'] for row in payload['parent_records']] == ['COMPLETED', 'NEEDS_RETRY']
    assert json.loads(capsys.readouterr().out)['mode'] == 'diagnostic'
    assert official.read_text() == 'previous official data'
    assert not (root / v2.GOAL_PROGRESS_HISTORY).exists()
    assert not (root / v2.GOAL_PROGRESS_LOCK).exists()
    assert v2.discover_unknown_batches()['eligible'] == []
    assert v2.resource_outputs() == []


def test_diagnostic_refuses_official_alias_and_wrong_manifest(publication_root):
    root = publication_root
    output, manifest, _ = _continuation_fixture(root)
    official = root / v2.GOAL_PROGRESS_NAME
    official.write_text('previous official data')
    alias = root / 'alias.json'
    alias.symlink_to(official)
    for target in (None, official, alias, root / '..' / root.name / official.name):
        with pytest.raises(ValueError, match='non-official|symlink'):
            v2.main(diagnostic_batch=output, diagnostic_manifest=manifest, output_path=target)
    wrong = root / 'wrong.json'
    wrong.write_text('{}')
    with pytest.raises(ValueError, match='does not match frozen-batch.json'):
        v2.main(diagnostic_batch=output, diagnostic_manifest=wrong, output_path=root / 'report.json')
    assert official.read_text() == 'previous official data'
    assert not (root / 'report.json').exists()


@pytest.mark.parametrize('explicit_output', [False, True])
def test_canonical_write_requires_approved_batch_before_lock(publication_root, monkeypatch, explicit_output):
    official = publication_root / v2.GOAL_PROGRESS_NAME
    official.write_bytes(b'old official')

    def no_audit(*args):
        pytest.fail('Bare canonical write must be refused before recompute')

    monkeypatch.setattr(v2, '_official_audit', no_audit)
    argv = ['audit', '--output', str(official)] if explicit_output else ['audit']
    monkeypatch.setattr(sys, 'argv', argv)
    with pytest.raises(SystemExit) as error:
        v2.cli()
    assert error.value.code == 1
    assert official.read_bytes() == b'old official'
    assert list(publication_root.iterdir()) == [official]


def test_prepare_only_can_use_default_path_without_approval(publication_root, monkeypatch):
    calls = []
    monkeypatch.setattr(v2, '_official_audit', lambda *args: calls.append(args))
    v2.main(prepare_only=True)
    assert calls == [(True, publication_root / v2.GOAL_PROGRESS_NAME, True, None)]
    assert list(publication_root.iterdir()) == []


@pytest.mark.parametrize('missing', ['slot', 'progress'])
def test_publishing_unrelated_batch_preserves_prior_report_when_evidence_is_missing(
        publication_root, monkeypatch, missing):
    root = publication_root
    first, first_manifest, first_current = _continuation_fixture(root / 'output-first')
    second, second_manifest, second_current = _continuation_fixture(
        root / 'output-second', parents=('C1#3',))
    _bind_evidence(_write_approval(first, first_manifest))
    initial = first_current | second_current

    def audit_fixture(prepare_only, write, official, required, discovery):
        current = dict(initial)
        published, _, attempts, _ = v2._apply_discovered_batches(
            current, set(initial), discovery, required)
        v2.write_goal_progress({
            'audit_engine': {'applied_new_batches': [
                {'output': v2.output_label(output), 'manifest': str(manifest)}
                for output, manifest in published]},
            'parent_records': list(current.values()),
            'discovered_continuation_attempts': attempts,
        }, write, official=official, before_replace=lambda: v2._recheck_publication(discovery, published))

    monkeypatch.setattr(v2, '_build_official_report', audit_fixture)
    official = root / v2.GOAL_PROGRESS_NAME
    v2.main(require_approved_batch=first)
    attempts = v2.read(official)['discovered_continuation_attempts']
    assert len(attempts) == len(first_current) and all(item['selected'] for item in attempts)
    previous = official.read_bytes()
    history = root / v2.GOAL_PROGRESS_HISTORY
    snapshots = {path.name: path.read_bytes() for path in history.iterdir()}

    _bind_evidence(_write_approval(second, second_manifest))
    lost = first / {'slot': 'T001/C1#1/slots/C1#1-r1.json', 'progress': 'progress.json'}[missing]
    evidence = lost.read_bytes()
    lost.unlink()
    with pytest.raises(ValueError, match=f'Previously published batch.*{first}'):
        v2.main(require_approved_batch=second)
    assert official.read_bytes() == previous
    assert {path.name: path.read_bytes() for path in history.iterdir()} == snapshots

    lost.write_bytes(evidence)
    v2.main(require_approved_batch=second)
    assert {item['output'] for item in v2.read(official)['audit_engine']['applied_new_batches']} == {
        str(first), str(second)}


def test_official_write_accepts_historical_empty_discovery_list(publication_root):
    official = publication_root / v2.GOAL_PROGRESS_NAME
    historical = json.loads(LEGACY_REPORT)
    historical['audit_engine'] = {'applied_new_batches': [], 'applied_new_batch_count': 0}
    previous = json.dumps(historical).encode()
    official.write_bytes(previous)

    v2.write_goal_progress({'audit_engine': {'applied_new_batches': [
        {'output': 'output-new', 'manifest': str(publication_root / 'manifest.json')},
    ]}}, official, official=True)
    old_digest = hashlib.sha256(previous).hexdigest()
    assert (publication_root / v2.GOAL_PROGRESS_HISTORY / f'{old_digest}.json').read_bytes() == previous


@pytest.mark.parametrize('outcome', ['evidence-bound', 'minimal', 'partial', 'lineage-failure'])
def test_required_publication_and_batch_atomicity(publication_root, monkeypatch, outcome):
    root = publication_root
    output, manifest, current = _continuation_fixture(root, fail_last=outcome == 'lineage-failure')
    before = dict(current)
    success = outcome == 'evidence-bound'
    if outcome != 'partial':
        approval = _write_approval(output, manifest)
        if outcome != 'minimal':
            _bind_evidence(approval)
    if success:
        unapproved = root / 'output-unapproved'
        _write_frozen(unapproved, manifest)
        _write_progress(unapproved)
        deferred = root / 'output-deferred'
        deferred_manifest = root / 'manifest-outside-scope.json'
        _write_manifest(deferred_manifest, [{'id': 'T001', 'parent_ids': ['outside'],
                                            'specification': {'path': 'specifications/T001.json'}}])
        _write_frozen(deferred, deferred_manifest)
        _write_progress(deferred, parent_id='outside')
        _bind_evidence(_write_approval(deferred, deferred_manifest))
    official = root / v2.GOAL_PROGRESS_NAME
    official.write_bytes(LEGACY_REPORT)

    def audit_fixture(prepare_only, write, official, required, discovery):
        # Run the real discovery and continuation path without the private historical layers.
        batches, statuses, attempts, errors = v2._apply_discovered_batches(
            current, set(before), discovery, required)
        resources = v2.resource_outputs(extra=[path for path, _ in batches])
        v2.write_goal_progress({
            'parent_records': list(current.values()), 'resources': list(map(str, resources)),
            **v2._discovery_report(discovery, batches, statuses, errors, attempts, official=official),
        }, write, official=official, before_replace=lambda: v2._recheck_publication(discovery, batches))

    monkeypatch.setattr(v2, '_build_official_report', audit_fixture)
    monkeypatch.setattr(sys, 'argv', ['audit', '--require-approved-batch', str(output), '--output', str(official)])
    sandbox = root / 'sandbox.json'
    if success:
        v2.cli()
        report = v2.read(official)
        assert {row['output'] for row in report['parent_records']} == {str(output)}
        assert report['resources'] == [str(output)]
        assert len(report['discovered_continuation_attempts']) == len(before)
        assert all(item['selected'] for item in report['discovered_continuation_attempts'])
        history = root / v2.GOAL_PROGRESS_HISTORY
        for raw in (LEGACY_REPORT, official.read_bytes()):
            assert (history / f'{hashlib.sha256(raw).hexdigest()}.json').read_bytes() == raw
        assert report['discovered_unregistered_batches'] == []
        assert report['discovery']['deferred_validation_errors'] == []
        assert report['discovery']['deferred_validation_error_count'] == 0
        assert set(report['discovered_batch_status']) == {output.name}
        assert unapproved.name not in official.read_text() and deferred.name not in official.read_text()
        v2.main(output_path=sandbox)
        diagnostics = v2.read(sandbox)
        assert diagnostics['discovered_unregistered_batches'][0]['output'] == unapproved.name
        assert diagnostics['discovered_unregistered_batches'][0]['binding_error']
        assert diagnostics['discovery']['deferred_validation_errors'][0]['output'] == deferred.name
        assert diagnostics['discovered_batch_status'][deferred.name]['status'] == 'AUDIT_DEFERRED'
        assert v2.read(official) == report
    else:
        with pytest.raises(SystemExit) as error:
            v2.cli()
        assert error.value.code == 1
        assert current == before
        assert official.read_bytes() == LEGACY_REPORT
        assert not (root / v2.GOAL_PROGRESS_HISTORY).exists()
        v2.main(output_path=sandbox)
        report = v2.read(sandbox)
        assert official.read_bytes() == LEGACY_REPORT
        assert report['resources'] == [] and report['discovered_continuation_attempts'] == []
        assert current == before
        if outcome == 'lineage-failure':
            assert 'not bound' in report['discovery']['deferred_validation_errors'][0]['error']


def test_atomic_output_failure_leaves_old_file(publication_root, monkeypatch):
    target = publication_root / 'report.json'
    target.write_bytes(b'old')

    def fail_replace(source, target):
        assert target.read_bytes() == b'old'
        assert v2.read(source) == {'new': True}
        raise OSError('simulated replace failure')

    monkeypatch.setattr(v2.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='replace failure'):
        v2.write_goal_progress({'new': True}, target)
    assert target.read_bytes() == b'old'
    assert sorted(publication_root.iterdir()) == [target]


def test_partial_terminal_is_diagnostic_only(publication_root, monkeypatch):
    output, manifest, _ = _continuation_fixture(publication_root)
    receipt_path = _write_approval(output, manifest)
    receipt = _write_launch_metadata(receipt_path)
    guard = Path(receipt['guard_state'])
    guard.write_text(json.dumps({**v2.read(guard), 'status': 'PARTIAL_COMPLETED_WITH_FAILURES'}))
    receipt['guard_state_sha256'] = hashlib.sha256(guard.read_bytes()).hexdigest()
    receipt_path.write_text(json.dumps(receipt))
    _bind_evidence(receipt_path)

    discovery = v2.discover_unknown_batches()
    assert discovery['eligible'] == []
    rejected = next(item for item in discovery['legacy'] if item['output'] == output.name)
    assert rejected['classification'] == 'publication_not_approved'
    assert 'Launcher guard' in rejected['binding_error']

    diagnostic = publication_root / 'partial-diagnostic.json'
    monkeypatch.setattr(sys, 'argv', [
        'audit', '--diagnostic-batch', str(output),
        '--diagnostic-manifest', str(manifest), '--output', str(diagnostic),
    ])
    v2.cli()
    report = v2.read(diagnostic)
    assert report['audit_engine']['mode'] == 'diagnostic'
    assert report['batch_status'][output.name]['status'] == 'FINISHED'
    assert v2.GOAL_PROGRESS_NAME not in {path.name for path in publication_root.iterdir()}


def test_official_lock_covers_recompute_in_another_process(publication_root):
    root = publication_root
    script = textwrap.dedent('''\
        import pathlib, sys
        import audit_goal_progress_v2 as audit
        audit.ROOT = pathlib.Path(sys.argv[1])
        def recompute(*args):
            print("entered recompute", flush=True)
        audit._official_audit = recompute
        print("ready", flush=True)
        audit.main(require_approved_batch=sys.argv[1])
    ''')
    env = {**os.environ, 'PYTHONPATH': str(Path(v2.__file__).parent),
           'HARDBENCH_AUDIT_ROOT': v2.read(v2.PLAN_PATH)['root'],
           'HARDBENCH_AUDIT_LAYER_PLAN': str(v2.PLAN_PATH)}
    with (root / v2.GOAL_PROGRESS_LOCK).open('w') as lock:
        v2.fcntl.flock(lock, v2.fcntl.LOCK_EX)
        with subprocess.Popen([sys.executable, '-c', script, str(root)], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            try:
                assert select.select([proc.stdout], [], [], 15)[0]
                assert proc.stdout.readline().strip() == 'ready'
                with pytest.raises(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.2)
                v2.fcntl.flock(lock, v2.fcntl.LOCK_UN)
                stdout, stderr = proc.communicate(timeout=10)
                assert proc.returncode == 0, stderr
                assert stdout.strip() == 'entered recompute'
            finally:
                if proc.poll() is None:
                    proc.kill()


# --------------------------------------------------------------- main-ruling


class TestMainRuling:
    def test_real_closure_appendix_loads(self):
        ruling = v2.discover_main_ruling()
        if ruling is None:  # closure appendix removed in a future root state
            pytest.skip('no main-ruling.json present')
        assert ruling['schema'] == v2.MAIN_RULING_SCHEMA
        assert ruling['terminal_state'] == 'MAIN_ADJUDICATED_REVIEWED_CONCLUSION'
        assert ruling['candidates_reference']['sha256_matches'] is True
        assert ruling['sha256'] == hashlib.sha256(
            Path(ruling['path']).read_bytes()).hexdigest()

    def test_candidates_hash_mismatch_raises(self, tmp_path, monkeypatch):
        (tmp_path / 'closure').mkdir()
        reference = hashlib.sha256(b'stale').hexdigest()
        (tmp_path / 'closure' / 'main-ruling.json').write_text(json.dumps({
            'schema': v2.MAIN_RULING_SCHEMA,
            'candidates_reference': {'path': 'candidates.json', 'sha256': reference},
            'rulings': {}, 'supplementary_appendix': {},
        }))
        (tmp_path / 'closure' / 'candidates.json').write_text('[]')
        monkeypatch.setattr(v2, 'ROOT', tmp_path)
        with pytest.raises(ValueError, match='candidates.json hash mismatch'):
            v2.discover_main_ruling()

    def test_multiple_rulings_rejected(self, tmp_path, monkeypatch):
        for name in ('closure-a', 'closure-b'):
            (tmp_path / name).mkdir()
            (tmp_path / name / 'main-ruling.json').write_text(json.dumps(
                {'schema': v2.MAIN_RULING_SCHEMA, 'rulings': {}, 'supplementary_appendix': {}}))
        monkeypatch.setattr(v2, 'ROOT', tmp_path)
        with pytest.raises(ValueError, match='Multiple main-ruling'):
            v2.discover_main_ruling()
