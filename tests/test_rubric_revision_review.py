"""Explicit draft review is source-bound and cannot manufacture a successful repair."""
import asyncio
import copy
import json
from pathlib import Path

import pytest

from app.services.rubric_design.service import fingerprint
from scripts.review_rubric_revisions import (prepare_revision, review_revisions, verify_reviewed_revision)


def inputs():
    original = {'checkpoint': 2, 'task_prompt': 'Judge at full extension. Press R to reset scores to zero.',
        'rubrics': [{'id': 'attack', 'text': 'Judge at release.', 'weight': 2.0},
                    {'id': 'reset', 'text': 'Press R to reset scores to zero.', 'weight': None}],
        'history': [{'checkpoint': 1, 'task_prompt': 'First build.', 'rubrics': []}]}
    proposed = copy.deepcopy(original)
    proposed['rubrics'][0]['text'] = 'Judge at full extension.'
    notes = [{'criterion_id': 'attack', 'reason': 'Release and full-extension instants differ; use explicit task instant.',
              'prompt_refs': [{'checkpoint': 2, 'quote': 'Judge at full extension.'}]}]
    return original, proposed, notes


def response(payload):
    return {'original_sha256': payload['original_sha256'], 'proposed_sha256': payload['proposed_sha256'],
        'parents': [{'criterion_id': row['id'], 'approved': True, 'issues': []}
                    for row in payload['original_request']['rubrics']], 'coverage_suggestions': []}


def provider(defect=None, expected_harness=None):
    async def call(work, prompt, name, harness, timeout, **options):
        assert name == 'revision-review' and options == {'data_only': True}
        if expected_harness is not None:
            assert harness == expected_harness
        payload = json.loads((work / 'request.json').read_text())
        assert set(payload) == {'original_request', 'proposed_request', 'original_sha256',
                                'proposed_sha256', 'changes', 'proposal_notes'}
        assert 'evidence' not in payload and 'candidate_pool' not in payload
        assert '不运行游戏' in prompt and '不重写正文' in prompt
        result = response(payload)
        if defect == 'wrong_hash':
            result['proposed_sha256'] = '0' * 64
        elif defect == 'missing_parent':
            result['parents'].pop()
        elif defect == 'duplicate_parent':
            result['parents'][1] = copy.deepcopy(result['parents'][0])
        elif defect == 'out_of_order':
            result['parents'].reverse()
        elif defect in {'reject', 'approved_issue', 'false_quote'}:
            result['parents'][0].update(approved=defect == 'approved_issue', issues=[{
                'reason': 'Review rejects an unsupported change; source counterexample given.',
                'original_quote': 'Judge at release.', 'proposed_quote': 'invented' if defect == 'false_quote' else 'Judge at full extension.',
                'prompt_refs': [{'checkpoint': 2, 'quote': 'Judge at full extension.'}]}])
        elif defect == 'rejected_without_issue':
            result['parents'][0]['approved'] = False
        elif defect == 'future_quote':
            result['coverage_suggestions'] = [{'prompt_ref': {'checkpoint': 3, 'quote': 'First build.'}, 'suggestion': 'Extra coverage.'}]
        elif defect == 'call_changed':
            (work / 'request.json').write_text('{}')
        elif defect == 'source_changed':
            payload['original_request']['task_prompt'] += ' Changed input.'
            (work / 'request.json').write_text(json.dumps(payload))
        return result
    return call


@pytest.mark.parametrize('defect', ['parent_missing', 'parent_added', 'parent_reordered', 'weight',
                                   'checkpoint', 'task_prompt', 'history', 'no_change', 'note_extra',
                                   'note_unchanged_parent', 'note_false_quote', 'note_duplicate'])
def test_illegal_proposal_is_rejected_before_calls_or_output(tmp_path, defect):
    original, proposed, notes = inputs()
    if defect == 'parent_missing':
        proposed['rubrics'].pop()
    elif defect == 'parent_added':
        proposed['rubrics'].append({'id': 'new', 'text': 'New rule', 'weight': 1})
    elif defect == 'parent_reordered':
        proposed['rubrics'].reverse()
    elif defect == 'weight':
        proposed['rubrics'][0]['weight'] = 3
    elif defect == 'checkpoint':
        proposed['checkpoint'] = 3
    elif defect == 'task_prompt':
        proposed['task_prompt'] += ' New requirement'
    elif defect == 'history':
        proposed['history'][0]['task_prompt'] += ' Changed history'
    elif defect == 'no_change':
        proposed = copy.deepcopy(original)
    elif defect == 'note_extra':
        notes[0]['evidence'] = 'private gameplay outcome'
    elif defect == 'note_unchanged_parent':
        notes[0]['criterion_id'] = 'reset'
    elif defect == 'note_false_quote':
        notes[0]['prompt_refs'][0]['quote'] = 'invented'
    else:
        notes *= 2
    async def unexpected(*args, **kwargs):
        pytest.fail('invalid input must fail before provider')
    output = tmp_path / 'review'
    with pytest.raises(ValueError):
        asyncio.run(review_revisions(original, proposed, output, notes=notes, model_call=unexpected))
    assert not output.exists()


@pytest.mark.parametrize('selected_harness', [None, 'codex+gpt-6.1-sol'])
def test_approved_explicit_text_preserves_full_request_and_hashes(tmp_path, selected_harness):
    original, proposed, notes = inputs()
    before = copy.deepcopy((original, proposed, notes))
    options = {} if selected_harness is None else {'harness': selected_harness}
    expected_harness = selected_harness or 'codex+gpt-6-astra'
    artifact = asyncio.run(review_revisions(original, proposed, tmp_path / 'review', notes=notes,
        model_call=provider(expected_harness=expected_harness), **options))
    exported = json.loads((tmp_path / 'review/reviewed-request.json').read_text())
    assert (original, proposed, notes) == before
    assert exported == proposed
    assert artifact['original_sha256'] == fingerprint(original)
    assert artifact['proposed_sha256'] == fingerprint(proposed)
    assert artifact['changed_parent_ids'] == ['attack']
    assert artifact['harness'] == expected_harness
    assert artifact['formal_ranking_ready'] is False and artifact['empirical_calibration_performed'] is False
    assert verify_reviewed_revision(artifact, exported)['reviewed_request_sha256'] == fingerprint(proposed)
    assert 'parent-audit' not in artifact['module']
    with pytest.raises(FileExistsError):
        asyncio.run(review_revisions(original, proposed, tmp_path / 'review', notes=notes, model_call=provider()))


@pytest.mark.parametrize('defect', ['wrong_hash', 'missing_parent', 'duplicate_parent', 'out_of_order',
                                   'approved_issue', 'rejected_without_issue', 'false_quote', 'future_quote',
                                   'call_changed', 'source_changed'])
def test_invalid_model_review_never_exports(tmp_path, defect):
    original, proposed, notes = inputs()
    output = tmp_path / 'review'
    with pytest.raises(ValueError):
        asyncio.run(review_revisions(original, proposed, output, notes=notes, model_call=provider(defect)))
    assert not (output / 'reviewed-request.json').exists()
    assert not (output / 'revision-review.json').exists()
    assert json.loads((output / 'feedback.json').read_text())['status'] == 'REVISION_REVIEW_INVALID'
    assert (output / 'independent-review/response.json').is_file()


def test_rejection_returns_feedback_and_never_decomposes_or_repairs(tmp_path):
    original, proposed, notes = inputs()
    async def unexpected(*args, **kwargs):
        pytest.fail('rejected review must not call decomposition')
    output = tmp_path / 'review'
    feedback = asyncio.run(review_revisions(original, proposed, output, notes=notes,
        model_call=provider('reject'), decompose_output=tmp_path / 'atoms', decompose=unexpected))
    assert feedback['status'] == 'REVISION_REJECTED'
    assert not (output / 'reviewed-request.json').exists()
    assert not (tmp_path / 'atoms').exists()
    assert json.loads((output / 'proposed-request.json').read_text()) == proposed


@pytest.mark.parametrize('defect', ['artifact', 'request', 'review_hash', 'missing_review', 'source', 'proposed'])
def test_downstream_verify_rechecks_source_review_and_exact_export(tmp_path, defect):
    original, proposed, notes = inputs()
    artifact = asyncio.run(review_revisions(original, proposed, tmp_path / 'review', notes=notes, model_call=provider()))
    exported = copy.deepcopy(proposed)
    if defect == 'artifact':
        artifact['proposal_notes'][0]['reason'] += ' changed'
    elif defect == 'request':
        exported['rubrics'][0]['text'] += ' changed'
    elif defect == 'review_hash':
        artifact['independent_review']['proposed_sha256'] = '0' * 64
    elif defect == 'missing_review':
        artifact['independent_review']['parents'].pop()
    elif defect == 'source':
        artifact['original_request']['task_prompt'] += ' changed'
    elif defect == 'proposed':
        artifact['proposed_request']['rubrics'][1]['text'] += ' changed'
    if defect != 'artifact':
        artifact['review_sha256'] = fingerprint({k: v for k, v in artifact.items() if k != 'review_sha256'})
    with pytest.raises(ValueError):
        verify_reviewed_revision(artifact, exported)


@pytest.mark.parametrize('publication', ['full', 'partial', 'failed'])
def test_decomposition_requires_review_gate_and_keeps_publication_status(tmp_path, publication):
    original, proposed, notes = inputs()
    calls = []
    async def decompose(payload, output, **options):
        calls.append(payload)
        artifact = json.loads((tmp_path / 'review/revision-review.json').read_text())
        verify_reviewed_revision(artifact, payload)
        assert options == {'harness_id': 'codex+gpt-6-astra', 'timeout': 1500, 'max_attempts': 2}
        output.mkdir()
        if publication == 'failed':
            raise RuntimeError('independent decomposition failed')
        return {'publication': publication}
    kwargs = dict(notes=notes, model_call=provider(), decompose_output=tmp_path / 'atoms', decompose=decompose)
    if publication == 'failed':
        with pytest.raises(RuntimeError):
            asyncio.run(review_revisions(original, proposed, tmp_path / 'review', **kwargs))
        receipt = json.loads((tmp_path / 'review/decomposition-binding.json').read_text())
        assert receipt['status'] == 'DECOMPOSITION_FAILED'
    else:
        asyncio.run(review_revisions(original, proposed, tmp_path / 'review', **kwargs))
        receipt = json.loads((tmp_path / 'atoms/revision-review-binding.json').read_text())
        assert receipt['publication'] == publication
        assert receipt['formal_ranking_ready'] is False
    assert calls == [proposed]


def test_additional_coverage_is_separate_from_minimal_revision_approval(tmp_path):
    original, proposed, notes = inputs()
    async def model(work, *args, **kwargs):
        payload = json.loads((work / 'request.json').read_text())
        approved = response(payload)
        approved['coverage_suggestions'] = [{'prompt_ref': {'checkpoint': 1, 'quote': 'First build.'},
                                              'suggestion': 'Review a separate new public requirement.'}]
        return approved
    artifact = asyncio.run(review_revisions(original, proposed, tmp_path / 'review', notes=notes, model_call=model))
    assert artifact['independent_review']['coverage_suggestions']
    assert json.loads((tmp_path / 'review/reviewed-request.json').read_text()) == proposed


def test_original_archive_mutation_cannot_publish_review(tmp_path):
    original, proposed, notes = inputs()
    async def model(work, *args, **kwargs):
        payload = json.loads((work / 'request.json').read_text())
        (work.parent / 'original-request.json').write_text('{}')
        return response(payload)
    output = tmp_path / 'review'
    with pytest.raises(ValueError, match='source archive changed'):
        asyncio.run(review_revisions(original, proposed, output, notes=notes, model_call=model))
    assert not (output / 'revision-review.json').exists()


def test_review_and_decomposition_outputs_cannot_collide(tmp_path):
    original, proposed, notes = inputs()
    output = tmp_path / 'review'
    with pytest.raises(ValueError, match='distinct output'):
        asyncio.run(review_revisions(original, proposed, output, notes=notes,
                                      model_call=provider(), decompose_output=output))
    assert not output.exists()


@pytest.mark.parametrize('selected_harness', [None, 'codex+gpt-6.1-sol'])
def test_cli_passes_only_explicit_draft_and_notes(tmp_path, monkeypatch, capsys, selected_harness):
    from scripts import review_rubric_revisions as script
    original, proposed, notes = inputs()
    for name, data in [('original', original), ('proposed', proposed), ('notes', notes)]:
        (tmp_path / f'{name}.json').write_text(json.dumps(data))
    async def review(before, after, output, **options):
        assert before == original and after == proposed
        assert options['notes'] == notes and options['harness'] == (selected_harness or 'codex+gpt-6-astra')
        assert options['decompose_output'] == tmp_path / 'atoms'
        return {'status': 'REVISION_REJECTED'}
    monkeypatch.setattr(script, 'review_revisions', review)
    argv = ['review_rubric_revisions.py', '--original', str(tmp_path / 'original.json'),
        '--proposed', str(tmp_path / 'proposed.json'), '--notes', str(tmp_path / 'notes.json'),
        '--output', str(tmp_path / 'review'), '--decompose-output', str(tmp_path / 'atoms')]
    if selected_harness is not None:
        argv.extend(['--harness', selected_harness])
    monkeypatch.setattr('sys.argv', argv)
    assert script.main() == 1
    assert json.loads(capsys.readouterr().out)['status'] == 'REVISION_REJECTED'
