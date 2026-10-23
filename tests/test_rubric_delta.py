"""A delta subset must bind reviewed full source, keep its denominator, and never fake full CP."""
import asyncio
import copy
import json

import pytest

from scripts.review_rubric_revisions import review_revisions
from scripts.decompose_rubric_delta import prepare_delta, decompose_delta
from test_rubric_revision_review import inputs, provider
from test_rubric_specification import specification


def fixture_spec(request, publication='full', harness='codex+gpt-6-astra'):
    spec = specification()
    spec.update(input=request, publication=publication, harness=harness)
    spec['detailed_rubrics'] = {'checkpoint': request['checkpoint'], 'rubrics': [
        {'criterion_id': row['id'], 'original_text': row['text'], 'weight': row['weight'],
         'requirements': [], 'unresolved': [{'source_quote': row['text'], 'reason': 'Fixture unresolved scope'}], 'atoms': []}
        for row in request['rubrics']]}
    spec['semantic_review'] = {'rubrics': [{'criterion_id': row['id'], 'issues': []} for row in request['rubrics']]}
    return spec


def reviewed(tmp_path, two=False):
    original, proposed, notes = inputs()
    if two:
        proposed['rubrics'][1]['text'] += ' After R.'
        # Fake test provider is used only for local protocol fixtures.
    artifact = asyncio.run(review_revisions(original, proposed, tmp_path / 'source-review',
                                             notes=notes, model_call=provider()))
    return artifact, proposed


@pytest.mark.parametrize('defect', ['changed_full', 'wrong_review', 'undeclared', 'duplicate', 'empty', 'unchanged'])
def test_invalid_delta_never_calls_provider_or_creates_output(tmp_path, defect):
    artifact, full = reviewed(tmp_path)
    ids = ['attack']
    if defect == 'changed_full':
        full['rubrics'][0]['text'] += ' new'
    elif defect == 'wrong_review':
        artifact['review_sha256'] = '0' * 64
    elif defect == 'undeclared':
        ids = ['unknown']
    elif defect == 'duplicate':
        ids *= 2
    elif defect == 'empty':
        ids = []
    else:
        ids = ['reset']
    with pytest.raises(ValueError):
        prepare_delta(artifact, full, ids)


def test_delta_preserves_history_weights_and_full_denominator(tmp_path):
    artifact, full = reviewed(tmp_path)
    original, subset, manifest = prepare_delta(artifact, full, ['attack'])
    assert original == full and subset['rubrics'] == full['rubrics'][:1]
    assert subset['task_prompt'] == full['task_prompt'] and subset['history'] == full['history']
    assert manifest['full_declared_parent_ids'] == ['attack', 'reset']
    assert manifest['excluded_ids'] == ['reset'] and manifest['full_declared_parent_count'] == 2
    assert manifest['selected_parent_count'] == 1
    assert manifest['complete_checkpoint_publication'] is False


@pytest.mark.parametrize('publication', ['full', 'partial', 'failed'])
@pytest.mark.parametrize('selected_harness', [None, 'codex+gpt-6.1-sol'])
def test_local_group_publication_never_becomes_full_checkpoint(tmp_path, publication, selected_harness):
    artifact, full = reviewed(tmp_path)
    calls = []
    options = {} if selected_harness is None else {'harness': selected_harness}
    expected_harness = selected_harness or 'codex+gpt-6-astra'
    async def decompose(request, output, **options):
        calls.append(request)
        assert options['harness_id'] == expected_harness
        assert [p['id'] for p in request['rubrics']] == ['attack']
        assert request['history'] == full['history']
        output.mkdir()
        if publication == 'failed':
            raise RuntimeError('controlled split failure')
        return fixture_spec(request, publication, harness=options['harness_id'])
    result = asyncio.run(decompose_delta(artifact, full, ['attack'], tmp_path / 'delta', decompose=decompose, **options))
    assert result['complete_checkpoint_publication'] is False and result['formal_ranking_ready'] is False
    assert result['full_declared_parent_count'] == 2 and result['excluded_ids'] == ['reset']
    group = result['groups'][0]
    assert group['status'] == ('DELTA_GROUP_FAILED' if publication == 'failed' else 'DELTA_GROUP_RETURNED')
    if publication != 'failed':
        assert group['publication'] == publication
    assert len(calls) == 1


def test_two_changed_parents_are_independent_small_groups_with_full_model_context(tmp_path):
    artifact, full = reviewed(tmp_path, two=True)
    calls = []
    async def provider(work, prompt, name, harness, timeout, **options):
        data = json.loads((work / 'request.json').read_text())
        assert data['full_reviewed_request_context'] == full
        assert data['delta_scope']['full_request_sha256']
        assert data['delta_scope']['complete_checkpoint_publication'] is False
        assert options == {'data_only': True}
        calls.append(data)
        return {'fixture': True}
    async def decompose(request, output, **options):
        output.mkdir()
        work = output / 'attempt-01'; work.mkdir()
        (work / 'request.json').write_text(json.dumps(request))
        await options['model_call'](work, 'split', 'decomposition', options['harness_id'], 900, data_only=True)
        return fixture_spec(request, harness=options['harness_id'])
    result = asyncio.run(decompose_delta(artifact, full, ['reset', 'attack'], tmp_path / 'delta',
                                         group_size=1, decompose=decompose, model_call=provider))
    assert [r['selected_ids'] for r in result['groups']] == [['attack'], ['reset']]
    assert len(calls) == 2 and result['selected_parent_count'] == 2
    assert result['complete_checkpoint_publication'] is False


def test_delta_provider_tampering_fails_group_and_preserves_other_group(tmp_path):
    artifact, full = reviewed(tmp_path, two=True)
    async def model(work, *args, **kwargs):
        data = json.loads((work / 'request.json').read_text())
        if data['rubrics'][0]['id'] == 'attack':
            (work / 'request.json').write_text('{}')
        return {'fixture': True}
    async def decompose(request, output, **options):
        output.mkdir(); work = output / 'attempt-01'; work.mkdir()
        (work / 'request.json').write_text(json.dumps(request))
        await options['model_call'](work, 'split', 'decomposition', options['harness_id'], 900, data_only=True)
        return fixture_spec(request, harness=options['harness_id'])
    result = asyncio.run(decompose_delta(artifact, full, ['attack', 'reset'], tmp_path / 'delta',
                                         decompose=decompose, model_call=model))
    assert [r['status'] for r in result['groups']] == ['DELTA_GROUP_FAILED', 'DELTA_GROUP_RETURNED']
    assert result['full_declared_parent_count'] == 2


def test_changed_parent_ledger_cannot_authorize_unchanged_scope(tmp_path):
    from app.services.rubric_design.service import fingerprint
    artifact, full = reviewed(tmp_path)
    artifact['changed_parent_ids'].append('reset')
    artifact['review_sha256'] = fingerprint({k: v for k, v in artifact.items() if k != 'review_sha256'})
    with pytest.raises(ValueError, match='changed-parent ledger'):
        prepare_delta(artifact, full, ['reset'])


@pytest.mark.parametrize('defect', ['input', 'review', 'harness'])
def test_returned_specification_requires_exact_input_and_independent_review(tmp_path, defect):
    artifact, full = reviewed(tmp_path)
    async def decompose(request, output, **options):
        output.mkdir()
        spec = fixture_spec(request)
        if defect == 'input':
            spec['input'] = copy.deepcopy(request)
            spec['input']['task_prompt'] += ' changed'
        elif defect == 'review':
            spec['semantic_review']['rubrics'] = []
        else:
            spec['harness'] = 'other-harness'
        return spec
    result = asyncio.run(decompose_delta(artifact, full, ['attack'], tmp_path / 'delta', decompose=decompose))
    assert result['groups'][0]['status'] == 'DELTA_GROUP_FAILED'
    assert result['complete_checkpoint_publication'] is False


@pytest.mark.parametrize('selected_harness', [None, 'codex+gpt-6.1-sol'])
def test_cli_forwards_default_astra_and_explicit_harness(tmp_path, monkeypatch, selected_harness):
    from scripts import decompose_rubric_delta as script
    artifact, full = reviewed(tmp_path)
    (tmp_path/'review.json').write_text(json.dumps(artifact))
    (tmp_path/'request.json').write_text(json.dumps(full))
    async def decompose(review, request, ids, output, **options):
        assert review == artifact and request == full and ids == ['attack']
        assert output == tmp_path/'delta'
        assert options['harness'] == (selected_harness or 'codex+gpt-6-astra')
        return {'status': 'DELTA_GROUPS_PROCESSED', 'groups': [{'status': 'DELTA_GROUP_RETURNED'}]}
    argv = ['decompose_rubric_delta.py', '--review', str(tmp_path/'review.json'),
            '--input', str(tmp_path/'request.json'), '--ids', 'attack', '--output', str(tmp_path/'delta')]
    if selected_harness is not None:
        argv.extend(['--harness', selected_harness])
    monkeypatch.setattr(script, 'decompose_delta', decompose)
    monkeypatch.setattr('sys.argv', argv)
    assert script.main() == 0
