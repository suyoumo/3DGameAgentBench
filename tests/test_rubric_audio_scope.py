import asyncio
import copy
import json
from pathlib import Path
import runpy

import pytest

from app.services.rubric_design.direct_authoring import author_atomic_rubrics, validate_direct_draft
from app.services.rubric_design.schema import Capabilities, DesignRequest
from app.services.rubric_design.service import fingerprint
from app.services.rubric_scope import EvaluationScope, scope_at_checkpoint, validate_scope
from app.services.rubric_specification import specification_hash, validate_rubric_specification


@pytest.fixture
def scoped():
    helpers = runpy.run_path(str(Path(__file__).with_name('test_direct_rubric_authoring.py')))
    request, draft, audit = helpers['request'](), helpers['draft'](), helpers['audit']()
    audio = 'Play a chime.'
    reason = 'Audio is excluded for this evaluation; preserve the reset action.'
    scope = {'exclude_audio': True, 'exclusions': [{'checkpoint': 2, 'source_quote': audio,
        'reason': reason, 'retained_quotes': ['Press R to reset scores to zero.']}]}
    request['task_prompt'] += ' ' + audio
    request['rubrics'].append({'id': 'sound', 'text': audio, 'weight': 9})
    draft['coverage'].append({'checkpoint': 2, 'source_quote': audio, 'property': 'Sound',
        'rubric_ids': [], 'disposition': 'out_of_scope', 'reason': reason})
    draft['original_audit'].append({'checkpoint': 2, 'criterion_id': 'sound',
        'disposition': 'out_of_scope', 'findings': [{'kind': 'SCOPE_EXCLUSION',
            'rubric_quote': audio, 'prompt_refs': [{'checkpoint': 2, 'quote': audio}],
            'explanation': reason, 'suggested_action': 'Keep in the scope ledger without scoring.'}]})
    audit['checked_original_ids'].append('sound')
    return request, draft, audit, scope


def model_for(draft, audit, observed=None):
    async def call(work, prompt, name, *args, **kwargs):
        if observed is not None:
            observed.append(json.loads((work / 'request.json').read_text()))
        return copy.deepcopy(draft if name == 'direct-authoring' else audit)
    return call


def test_audio_scope_preserves_prompt_audit_and_mixed_non_audio_but_excludes_score_denominator(scoped, tmp_path):
    request, draft, audit, scope = scoped
    observed = []
    before = copy.deepcopy(request)
    artifact = asyncio.run(author_atomic_rubrics(request, tmp_path / 'run', task_id='T001',
        evaluation_scope=scope, model_call=model_for(draft, audit, observed)))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    assert request == before and spec['input']['task_prompt'] == request['task_prompt']
    assert all(p['evaluation_scope'] == scope for p in observed)
    assert spec['authoring_source']['original_request'] == before
    assert spec['authoring_source']['evaluation_scope'] == artifact['evaluation_scope'] == scope
    assert artifact['readiness']['unresolved_prompt_requirements'] == 0
    assert artifact['readiness']['capability_gap_parent_ids'] == []
    # The existing scorer gets only these two parents, never the 9-weight audio original.
    assert len(spec['input']['rubrics']) == 2
    assert sum(p['weight'] for p in spec['input']['rubrics']) == 2
    assert all(p['id'] != 'sound' for p in spec['input']['rubrics'])
    assert spec['authoring_source']['coverage'][-1]['disposition'] == 'out_of_scope'
    assert validate_rubric_specification(spec) == spec
    assert artifact['specification_sha256'] == specification_hash(spec)
    assert artifact['authoring_sha256'] == fingerprint({k: v for k, v in artifact.items() if k != 'authoring_sha256'})


def test_scoped_calibration_only_passes_non_audio_criteria_and_retains_scope(scoped, tmp_path):
    from app.services.rubric_design.direct_calibration import calibrate_authored
    request, draft, audit, scope = scoped
    asyncio.run(author_atomic_rubrics(request, tmp_path / 'run', task_id='T001',
        evaluation_scope=scope, model_call=model_for(draft, audit)))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    game = tmp_path / 'game'
    game.mkdir()
    (game / 'index.html').write_text('<html>frozen game</html>')
    calls = []
    async def evaluate(**kwargs):
        calls.append(kwargs)
        assert kwargs['rubric_specification']['evaluation_scope'] == scope
        assert len(kwargs['criteria']) == 2
        assert all(c['id'] != 'sound' for c in kwargs['criteria'])
        cid = kwargs['rubric_specification']['detailed_rubrics']['rubrics'][0]['criterion_id']
        return [{'criterion_id': cid, 'passed': True, 'evidence_type': 'scene_harness'}], {}
    report = asyncio.run(calibrate_authored(spec, source=game, entry='index.html',
        destination=tmp_path / 'calibration', evaluator=evaluate))
    assert len(calls) == 2
    assert report['evaluation_scope'] == scope
    assert report['scoring']['declared'] == report['scoring']['judged'] == 2
    assert report['scoring']['score'] == 1
    assert all(r['criterion_id'] != 'sound' for r in report['results'])


@pytest.mark.parametrize('defect', ['missing_exclusion', 'expanded_exclusion', 'scored_exclusion',
    'changed_reason', 'missing_retained', 'unresolved_retained', 'mixed_old_excluded',
    'audio_channel', 'unresolved_audio', 'unquoted_audit'])
def test_scope_validator_rejects_scope_drift_and_non_audio_deletion(scoped, defect):
    request, draft, _, scope = scoped
    if defect == 'missing_exclusion':
        draft['coverage'].pop()
    elif defect == 'expanded_exclusion':
        draft['coverage'][-1]['source_quote'] = request['task_prompt']
    elif defect == 'scored_exclusion':
        draft['coverage'][-1].update(disposition='covered', rubric_ids=[draft['parents'][0]['id']])
    elif defect == 'changed_reason':
        draft['coverage'][-1]['reason'] = 'The game failed to play audio.'
    elif defect == 'missing_retained':
        draft['coverage'].pop(1)
    elif defect == 'unresolved_retained':
        draft['coverage'][1]['disposition'] = 'unresolved'
    elif defect == 'mixed_old_excluded':
        draft['original_audit'][1].update(disposition='out_of_scope', findings=[{
            **draft['original_audit'][-1]['findings'][0], 'rubric_quote': request['rubrics'][1]['text']}])
    elif defect == 'audio_channel':
        draft['parents'][0]['testability'].update(channels=['audio'], status='capability_gap')
    elif defect == 'unresolved_audio':
        draft['detailed_rubrics']['rubrics'][0]['unresolved'].append({
            'source_quote': 'Play a chime.', 'reason': 'No recording available.'})
    else:
        draft['original_audit'][-1]['findings'][0]['rubric_quote'] = 'chime'
    with pytest.raises(ValueError):
        validate_direct_draft(draft, request, Capabilities(), scope)


def test_out_of_scope_cannot_be_invented_without_explicit_scope(scoped):
    request, draft, _, _ = scoped
    with pytest.raises(ValueError):
        validate_direct_draft(draft, request, Capabilities())


@pytest.mark.parametrize('defect', ['top_removed', 'top_changed', 'source_removed', 'source_changed', 'audio_leak'])
def test_export_rechecks_frozen_scope_and_audio_evidence(scoped, tmp_path, defect):
    request, draft, audit, scope = scoped
    asyncio.run(author_atomic_rubrics(request, tmp_path / 'run', task_id='T001', evaluation_scope=scope,
        model_call=model_for(draft, audit)))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    if defect == 'top_removed':
        spec.pop('evaluation_scope')
    elif defect == 'top_changed':
        spec['evaluation_scope']['exclusions'] = []
    elif defect == 'source_removed':
        spec['authoring_source'].pop('evaluation_scope')
    elif defect == 'source_changed':
        spec['authoring_source']['evaluation_scope']['exclusions'] = []
    else:
        spec['authoring_source']['parents'][0]['testability'].update(channels=['audio'], status='capability_gap')
    with pytest.raises(ValueError):
        validate_rubric_specification(spec)


def test_empty_scope_stays_explicit_and_history_audio_is_still_forbidden(scoped):
    request, draft, _, scope = scoped
    request['history'][0]['task_prompt'] += ' Play music.'
    scope['exclusions'].insert(0, {'checkpoint': 1, 'source_quote': 'Play music.', 'reason': 'Audio excluded.'})
    validate_direct_draft(draft, request, Capabilities(), scope)
    draft['detailed_rubrics']['rubrics'][0]['unresolved'].append({
        'source_quote': 'Play music.', 'reason': 'History audio cannot be captured.'})
    with pytest.raises(ValueError, match='excluded audio fragment'):
        validate_direct_draft(draft, request, Capabilities(), scope)
    assert scope_at_checkpoint(EvaluationScope.model_validate(scope), 1)['exclusions'] == [
        {**scope['exclusions'][0], 'retained_quotes': []}]
    assert scope_at_checkpoint(EvaluationScope(exclude_audio=True, exclusions=[]), 1) == {
        'exclude_audio': True, 'exclusions': []}


def test_legacy_models_and_specs_serialize_without_scope_defaults(tmp_path):
    helpers = runpy.run_path(str(Path(__file__).with_name('test_direct_rubric_authoring.py')))
    design = {'task_id': 'T001', 'rounds': [{'checkpoint': 1, 'task_prompt': 'Reset.'}]}
    assert 'evaluation_scope' not in DesignRequest.model_validate(design).model_dump(mode='json')
    asyncio.run(author_atomic_rubrics(helpers['request'](), tmp_path / 'run', task_id='T001',
                                    model_call=helpers['worker']()))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    digest = specification_hash(spec)
    assert 'evaluation_scope' not in spec and 'evaluation_scope' not in spec['authoring_source']
    assert specification_hash(validate_rubric_specification(spec)) == digest


def test_revision_reason_is_frozen_and_scope_migration_keeps_real_old_provenance(scoped, tmp_path):
    request, draft, audit, scope = scoped
    # A legacy artifact had no scope and treated the audio original as blocked.
    legacy = copy.deepcopy(draft)
    legacy['coverage'][-1].update(disposition='unresolved', reason='No audio evidence.')
    legacy['original_audit'][-1].update(disposition='block', findings=[{
        'kind': 'UNSUPPORTED_EVIDENCE', 'rubric_quote': 'Play a chime.', 'prompt_refs': [],
        'explanation': 'No audio evidence.', 'suggested_action': 'Revisit scope.'}])
    asyncio.run(author_atomic_rubrics(request, tmp_path / 'old', task_id='T001', model_call=model_for(legacy, audit)))
    observed = []
    reason = 'Exclude sound while preserving the reset action and its existing timing.'
    artifact = asyncio.run(author_atomic_rubrics(request, tmp_path / 'new', task_id='T001',
        revise_from=tmp_path / 'old/authoring.json', revision_reason=reason, evaluation_scope=scope,
        model_call=model_for(draft, audit, observed)))
    assert all(p['revision_reason'] == reason for p in observed)
    assert artifact['revision_reason'] == artifact['revised_from']['revision_reason'] == reason
    assert artifact['revised_from']['evaluation_scope_change']['previous_sha256'] == fingerprint(None)
    assert (tmp_path / 'old/authoring.json').is_file()
    with pytest.raises(ValueError, match='frozen evaluation scope'):
        asyncio.run(author_atomic_rubrics(request, tmp_path / 'lost', task_id='T001',
            revise_from=tmp_path / 'new/authoring.json', model_call=model_for(legacy, audit)))


@pytest.mark.parametrize('reason', ['', '   ', 'Explain revision'])
def test_revision_reason_requires_a_real_bound_revision(scoped, tmp_path, reason):
    request, draft, audit, _ = scoped
    with pytest.raises(ValueError, match='revision_reason requires revise_from'):
        asyncio.run(author_atomic_rubrics(request, tmp_path / 'bad', task_id='T001',
            revision_reason=reason, model_call=model_for(draft, audit)))


def test_exclusions_are_exact_prompt_fragments_and_cannot_overlap_retained_text(scoped):
    request, _, _, scope = scoped
    contexts = {r['checkpoint']: type('Context', (), r) for r in [*request['history'], request]}
    for changed in [dict(scope['exclusions'][0], source_quote='Invented sound'),
                    dict(scope['exclusions'][0], retained_quotes=['Play a chime.'])]:
        with pytest.raises(ValueError):
            validate_scope(EvaluationScope(exclude_audio=True, exclusions=[changed]), contexts)


def test_reuse_cannot_drop_an_explicit_empty_scope(tmp_path):
    helpers = runpy.run_path(str(Path(__file__).with_name('test_direct_rubric_authoring.py')))
    asyncio.run(author_atomic_rubrics(helpers['request'](), tmp_path / 'scoped', task_id='T001',
        evaluation_scope={'exclude_audio': True, 'exclusions': []}, model_call=helpers['worker']()))
    with pytest.raises(ValueError, match='reused draft'):
        asyncio.run(author_atomic_rubrics(helpers['request'](), tmp_path / 'lost', task_id='T001',
            reuse_draft=tmp_path / 'scoped/attempt-01/author/response.json', model_call=helpers['worker']()))


def test_legacy_design_route_rejects_scope_before_it_can_drop_frozen_metadata(tmp_path):
    from app.services.rubric_design.service import design_rubrics, export_requests
    request = DesignRequest.model_validate({'task_id': 'T001', 'rounds': [
        {'checkpoint': 1, 'task_prompt': 'Reset.'}],
        'evaluation_scope': {'exclude_audio': True, 'exclusions': []}})
    with pytest.raises(ValueError, match='direct public/hidden'):
        asyncio.run(design_rubrics(request, tmp_path / 'legacy'))
    with pytest.raises(ValueError, match='direct public/hidden'):
        export_requests(None, None, request)
    assert not (tmp_path / 'legacy').exists()


def test_history_exclusion_rejected_with_exact_current_scope_difference(scoped):
    request, draft, _, scope = scoped
    quote = 'Play music.'
    request['history'][0]['task_prompt'] += ' ' + quote
    scope['exclusions'].insert(0, {'checkpoint': 1, 'source_quote': quote,
        'reason': 'Historical audio excluded.', 'retained_quotes': ['Press Enter to start.']})
    draft['coverage'].append({'checkpoint': 1, 'source_quote': quote, 'property': 'History audio',
        'rubric_ids': [], 'disposition': 'out_of_scope', 'reason': 'Historical audio excluded.'})
    draft['coverage'].pop(2)  # Also omit the required current exclusion.
    before = copy.deepcopy(draft)
    with pytest.raises(ValueError) as error:
        validate_direct_draft(draft, request, Capabilities(), scope)
    message = str(error.value)
    assert 'missing=[(2, \'Play a chime.\')]' in message
    assert 'unexpected=[(1, \'Play music.\')]' in message
    assert 'parent prompt_refs' in message
    assert draft == before


def test_history_retained_coverage_points_to_parent_sources(scoped):
    request, draft, _, scope = scoped
    draft['coverage'].append({'checkpoint': 1, 'source_quote': 'Press Enter to start.',
        'property': 'Historical retained control', 'rubric_ids': [draft['parents'][0]['id']],
        'disposition': 'covered', 'reason': 'History remains relevant.'})
    with pytest.raises(ValueError) as error:
        validate_direct_draft(draft, request, Capabilities(), scope)
    assert '(1, \'Press Enter to start.\')' in str(error.value)
    assert 'parent prompt_refs' in str(error.value)
    assert 'current checkpoint=2' in str(error.value)


def test_scope_audit_feedback_lists_illegal_and_allowed_refs(scoped):
    request, draft, _, scope = scoped
    draft['original_audit'][-1]['findings'][0]['prompt_refs'].append({
        'checkpoint': 2, 'quote': 'Press R to reset scores to zero.'})
    with pytest.raises(ValueError) as error:
        validate_direct_draft(draft, request, Capabilities(), scope)
    message = str(error.value)
    assert 'sound' in message and 'illegal=[(2, \'Press R to reset scores to zero.\')]' in message
    assert 'allowed=[(2, \'Play a chime.\')]' in message
    assert 'non-audio' in message and 'parent prompt_refs' in message


def test_current_scope_template_preserves_full_history_scope_without_history_coverage(scoped, tmp_path):
    request, draft, audit, scope = scoped
    request['history'][0]['task_prompt'] += ' Play music.'
    scope['exclusions'].insert(0, {'checkpoint': 1, 'source_quote': 'Play music.',
        'reason': 'Historical audio excluded.', 'retained_quotes': ['Press Enter to start.']})
    # Historical non-audio provenance remains legal without copying it into coverage.
    draft['parents'][0]['prompt_refs'].append({'checkpoint': 1, 'quote': 'Press Enter to start.'})
    observed = []
    asyncio.run(author_atomic_rubrics(request, tmp_path / 'run', task_id='T001',
        evaluation_scope=scope, model_call=model_for(draft, audit, observed)))
    for payload in observed:
        assert payload['evaluation_scope'] == scope
        template = payload['current_scope_coverage_template']
        assert template['checkpoint'] == 2
        assert [{k: row[k] for k in ('checkpoint', 'source_quote', 'rubric_ids', 'disposition', 'reason')}
                for row in template['out_of_scope']] == [{k: draft['coverage'][-1][k]
                    for k in ('checkpoint', 'source_quote', 'rubric_ids', 'disposition', 'reason')}]
        assert [row['source_quote'] for row in template['retained']] == ['Press R to reset scores to zero.']
        assert all(row['checkpoint'] == 2 for row in template['out_of_scope'] + template['retained'])


@pytest.mark.parametrize('template_state', ['absent', 'mismatched'])
def test_scoped_reuse_accepts_legacy_missing_hint_but_rejects_changed_hint(scoped, tmp_path, template_state):
    request, draft, audit, scope = scoped
    asyncio.run(author_atomic_rubrics(request, tmp_path / 'seed', task_id='T001',
        evaluation_scope=scope, model_call=model_for(draft, audit)))
    work = tmp_path / 'seed/attempt-01/author'
    payload = json.loads((work / 'request.json').read_text())
    if template_state == 'absent':
        payload.pop('current_scope_coverage_template')
    else:
        payload['current_scope_coverage_template']['out_of_scope'] = []
    (work / 'request.json').write_text(json.dumps(payload))
    calls = []
    async def fresh_audit(work, prompt, name, *args, **kwargs):
        calls.append(name)
        assert name == 'direct-review'  # Generation is reused, audit is always fresh.
        return copy.deepcopy(audit)
    async def reuse():
        return await author_atomic_rubrics(request, tmp_path / 'reuse', task_id='T001',
            evaluation_scope=scope, reuse_draft=work / 'response.json', model_call=fresh_audit)
    if template_state == 'absent':
        artifact = asyncio.run(reuse())
        assert artifact['evaluation_scope'] == scope
        assert calls == ['direct-review']
    else:
        with pytest.raises(ValueError, match='reused draft'):
            asyncio.run(reuse())
        assert calls == []
