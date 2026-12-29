import asyncio
import copy
import hashlib
import json
from pathlib import Path
import runpy

from PIL import Image
import pytest

from app.services.rubric_design.direct_authoring import author_atomic_rubrics
from app.services.rubric_design.hidden_authoring import author_hidden_atomic
from app.services.rubric_design.schema import DesignRequest
from app.services.rubric_design.service import discovery_scope
from app.services.rubric_specification import validate_rubric_specification
from app.services.rubric_specification import specification_hash


@pytest.fixture
def inputs(tmp_path):
    f = runpy.run_path(str(Path(__file__).with_name('test_direct_rubric_authoring.py')))
    request, draft, audit = f['request'](), f['draft'](), f['audit']()
    specs = []
    rounds = []
    for cp in [1, 2]:
        source = copy.deepcopy(request)
        source['checkpoint'] = cp
        source['history'] = [] if cp == 1 else [{'checkpoint': 1, 'task_prompt': request['task_prompt'], 'rubrics': []}]
        candidate = json.loads(json.dumps(draft).replace('CP02', f'CP{cp:02d}').replace('"checkpoint": 2', f'"checkpoint": {cp}'))
        findings = json.loads(json.dumps(audit).replace('CP02', f'CP{cp:02d}'))
        async def model(work, prompt, name, *args, **kwargs):
            return candidate if name == 'direct-authoring' else findings
        dest = tmp_path / f'public-{cp}'
        asyncio.run(author_atomic_rubrics(source, dest, task_id='T001', max_attempts=1, model_call=model))
        specs.append(json.loads((dest / 'detailed_rubrics.json').read_text()))
        rounds.append({'checkpoint': cp, 'task_prompt': source['task_prompt'], 'original_rubrics': source['rubrics']})
    design = {'task_id': 'T001', 'rounds': rounds, 'evidence': [], 'expected_candidates': []}
    hidden = copy.deepcopy(draft['detailed_rubrics'])
    hidden['rubrics'] = hidden['rubrics'][:1]
    hidden = json.loads(json.dumps(hidden).replace('T001-CP02-P01', 'T001-H01'))
    text = hidden['rubrics'][0]['original_text']
    parent = {'id': 'T001-H01', 'checkpoint': 2, 'origin_checkpoint': 1, 'text': text,
        'observable': 'Controlled action feedback', 'basis': 'implicit_task_requirement',
        'normative_reason': 'An action must have interpretable feedback.',
        'prompt_refs': [{'checkpoint': 1, 'quote': text}], 'evidence_ids': [],
        'valid_alternative': 'Accept any equivalent visible feedback.',
        'distinction_from_public': 'Feedback rather than timing.',
        'final_applicability': 'The action remains present at the final checkpoint.',
        'testability': draft['parents'][0]['testability']}
    candidate = {'parents': [parent], 'detailed_rubrics': hidden, 'rejected_ideas': []}
    findings = {'checked_original_ids': [], 'checked_parent_ids': ['T001-H01'],
        'issues': ['This fixture intentionally overlaps public; preserve this finding.'],
        'semantic_audit': {'rubrics': [{'criterion_id': 'T001-H01', 'issues': []}]}}
    return design, specs, candidate, findings


def test_hidden_exports_final_only_without_approval_or_public_mutation(inputs, tmp_path):
    design, specs, candidate, findings = inputs
    before = copy.deepcopy(specs)
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        payload = json.loads((work / 'request.json').read_text())
        assert len(payload['public_rubrics']) == 4
        if name == 'hidden-audit':
            assert 'review_feedback' not in payload and 'previous_candidate' not in payload
        return candidate if name == 'hidden-authoring' else findings
    result = asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=model, max_attempts=1))
    spec = json.loads((tmp_path / 'hidden/detailed_rubrics.json').read_text())
    assert validate_rubric_specification(spec)['rubric_track'] == 'hidden'
    assert specs == before and spec['input']['checkpoint'] == 2
    assert len(spec['input']['rubrics']) == 1
    assert result['readiness']['open_semantic_findings'] == 1
    assert result['readiness']['formal_ranking_ready'] is False
    assert calls == ['hidden-authoring', 'hidden-audit']


def test_hidden_mining_rejects_mixed_track_public_source(inputs, tmp_path):
    design, specs, _, _ = inputs
    parents = specs[-1]['input']['rubrics']
    specs[-1]['parent_tracks'] = {parents[0]['id']: 'public', parents[1]['id']: 'hidden'}

    async def forbidden(*args, **kwargs):
        pytest.fail('A hidden parent must never enter the public source prompt')

    with pytest.raises(ValueError, match='public source prompt or track mismatch'):
        asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=forbidden))
    assert not (tmp_path / 'hidden').exists()


def test_zero_hidden_is_audited_without_dummy_criteria(inputs, tmp_path):
    design, specs, _, _ = inputs
    async def model(work, prompt, name, *args, **kwargs):
        return ({'parents': [], 'detailed_rubrics': None, 'rejected_ideas': ['No justified addition.']}
                if name == 'hidden-authoring' else {'checked_original_ids': [], 'checked_parent_ids': [],
                    'issues': [], 'semantic_audit': {'rubrics': []}})
    result = asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=model))
    assert result['status'] == 'AUDITED_EMPTY_HIDDEN'
    assert not (tmp_path / 'hidden/detailed_rubrics.json').exists()


@pytest.fixture
def scoped_inputs(inputs, tmp_path):
    design, originals, candidate, findings = copy.deepcopy(inputs)
    scope = {'exclude_audio': True, 'exclusions': []}
    design['evaluation_scope'] = scope
    specs = []
    for original in originals:
        source = original['authoring_source']
        draft = {k: source[k] for k in ['checkpoint', 'parents', 'original_audit', 'coverage']}
        draft['detailed_rubrics'] = original['detailed_rubrics']
        async def model(work, prompt, name, *args, **kwargs):
            return draft if name == 'direct-authoring' else original['joint_audit']
        dest = tmp_path / f"scoped-public-{source['checkpoint']}"
        asyncio.run(author_atomic_rubrics(source['original_request'], dest, task_id='T001',
            evaluation_scope=scope, model_call=model, max_attempts=1))
        specs.append(json.loads((dest / 'detailed_rubrics.json').read_text()))
    return design, specs, candidate, findings


def test_hidden_scope_is_frozen_and_revalidated_without_audio_capability_gap(scoped_inputs, tmp_path):
    design, specs, candidate, findings = scoped_inputs
    observed = []
    async def model(work, prompt, name, *args, **kwargs):
        observed.append(json.loads((work / 'request.json').read_text())['evaluation_scope'])
        return candidate if name == 'hidden-authoring' else findings
    artifact = asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=model, max_attempts=1))
    spec = json.loads((tmp_path / 'hidden/detailed_rubrics.json').read_text())
    assert artifact['evaluation_scope'] == design['evaluation_scope']
    assert observed == [design['evaluation_scope']] * 2
    assert validate_rubric_specification(spec) == spec
    for defect in ['audio_parent', 'missing_source', 'removed_scope']:
        changed = copy.deepcopy(spec)
        if defect == 'audio_parent':
            changed['hidden_scope_source']['parents'][0]['testability'].update(channels=['audio'], status='capability_gap')
        elif defect == 'missing_source':
            changed.pop('hidden_scope_source')
        else:
            changed.pop('evaluation_scope')
        with pytest.raises(ValueError):
            validate_rubric_specification(changed)


@pytest.mark.parametrize('changed_part', ['hidden', 'public'])
def test_hidden_cannot_silently_use_different_scope(scoped_inputs, tmp_path, changed_part):
    design, specs, _, _ = scoped_inputs
    if changed_part == 'hidden':
        design.pop('evaluation_scope')
    else:
        specs[0].pop('evaluation_scope')
        specs[0]['authoring_source'].pop('evaluation_scope')
    async def forbidden(*args, **kwargs):
        pytest.fail('scope mismatch must fail before remote calls')
    with pytest.raises(ValueError, match='evaluation scopes differ'):
        asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=forbidden))


def test_hidden_audio_parent_is_rejected_before_audit_even_with_capability_gap(scoped_inputs, tmp_path):
    design, specs, candidate, _ = scoped_inputs
    candidate['parents'][0]['testability'].update(channels=['audio'], status='capability_gap')
    names = []
    async def model(work, prompt, name, *args, **kwargs):
        names.append(name)
        return candidate
    with pytest.raises(ValueError, match='exclude_audio forbids scored audio parents'):
        asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=model, max_attempts=1))
    assert names == ['hidden-authoring']


@pytest.fixture
def legacy_certified_inputs(inputs):
    design, specs, candidate, findings = copy.deepcopy(inputs)
    design['evaluation_scope'] = {'exclude_audio': True, 'exclusions': []}
    certificates = [{'protocol': 'legacy_public_empty_audio_scope_v1',
        'checkpoint': spec['input']['checkpoint'], 'specification_sha256': specification_hash(spec),
        'input_sha256': 'a' * 64, 'evaluation_scope': design['evaluation_scope'],
        'review': {'audio_obligations_present': False,
            'checked_sources': ['original_prompt', 'history', 'parents', 'atoms', 'unresolved', 'testability'],
            'reason': 'Caller reviewed all sources and confirmed no audio obligation; sound impossibility argument is a logic phrase.'}}
        for spec in specs]
    return design, specs, candidate, findings, certificates


def test_legacy_public_empty_scope_certificate_preserves_old_spec_bytes_and_freezes_proof(legacy_certified_inputs, tmp_path):
    design, specs, candidate, findings, certificates = legacy_certified_inputs
    before = copy.deepcopy(specs)
    observed = []
    async def model(work, prompt, name, *args, **kwargs):
        observed.append(json.loads((work / 'request.json').read_text())['legacy_public_scope_certificates'])
        return candidate if name == 'hidden-authoring' else findings
    result = asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=model,
        max_attempts=1, legacy_public_scope_certificates=certificates))
    spec = json.loads((tmp_path / 'hidden/detailed_rubrics.json').read_text())
    assert specs == before
    assert all('evaluation_scope' not in old for old in specs)
    assert result['legacy_public_scope_certificates'] == certificates
    assert spec['hidden_scope_source']['legacy_public_scope_certificates'] == certificates
    assert observed == [certificates] * 2
    assert validate_rubric_specification(spec) == spec
    for defect in ['top_hash', 'source_removed', 'both_removed', 'public_hash', 'review']:
        changed = copy.deepcopy(spec)
        if defect == 'top_hash':
            changed['legacy_public_scope_certificates'][0]['specification_sha256'] = '0' * 64
        elif defect == 'source_removed':
            changed['hidden_scope_source'].pop('legacy_public_scope_certificates')
        elif defect == 'both_removed':
            changed.pop('legacy_public_scope_certificates')
            changed['hidden_scope_source'].pop('legacy_public_scope_certificates')
        elif defect == 'public_hash':
            changed['public_specification_hashes']['1'] = '0' * 64
        else:
            changed['legacy_public_scope_certificates'][0]['review']['audio_obligations_present'] = True
            changed['hidden_scope_source']['legacy_public_scope_certificates'] = copy.deepcopy(changed['legacy_public_scope_certificates'])
        with pytest.raises(ValueError):
            validate_rubric_specification(changed)


@pytest.mark.parametrize('defect', ['missing', 'hash', 'checkpoint', 'duplicate', 'review', 'empty_review', 'nonempty_scope', 'history_audio'])
def test_legacy_public_scope_certificate_must_be_complete_bound_and_only_empty_prefix(legacy_certified_inputs, tmp_path, defect):
    design, specs, _, _, certificates = legacy_certified_inputs
    if defect == 'missing':
        certificates.pop()
    elif defect == 'hash':
        certificates[0]['specification_sha256'] = '0' * 64
    elif defect == 'checkpoint':
        certificates[0]['checkpoint'] = 9
    elif defect == 'duplicate':
        certificates.append(copy.deepcopy(certificates[0]))
    elif defect == 'review':
        certificates[0]['review']['audio_obligations_present'] = True
    elif defect == 'empty_review':
        certificates[0]['review']['checked_sources'] = []
    elif defect == 'nonempty_scope':
        certificates[0]['evaluation_scope'] = {'exclude_audio': True, 'exclusions': [
            {'checkpoint': 1, 'source_quote': 'sound', 'reason': 'Sound excluded.'}]}
    else:
        design['rounds'][0]['task_prompt'] += ' Play a chime.'
        design['evaluation_scope'] = {'exclude_audio': True, 'exclusions': [
            {'checkpoint': 1, 'source_quote': 'Play a chime.', 'reason': 'Audio excluded.'}]}
        # CP2 has no current audio, but its history prefix is nonempty.
        certificates = certificates[1:]
    async def forbidden(*args, **kwargs):
        pytest.fail('invalid compatibility proof must fail before any model call')
    with pytest.raises(ValueError):
        asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=forbidden,
            legacy_public_scope_certificates=certificates))


def test_legacy_scope_certificate_cannot_override_declared_audio_parent(legacy_certified_inputs, tmp_path):
    design, specs, _, _, certificates = legacy_certified_inputs
    specs[0]['authoring_source']['parents'][0]['testability'].update(channels=['audio'], status='capability_gap')
    certificates[0]['specification_sha256'] = specification_hash(specs[0])
    async def forbidden(*args, **kwargs):
        pytest.fail('a declared audio parent must be rejected even with a caller certificate')
    with pytest.raises(ValueError, match='exclude_audio forbids scored audio parents'):
        asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=forbidden,
            legacy_public_scope_certificates=certificates))


def test_discovery_requires_all_five_and_verified_bytes(inputs, tmp_path):
    design, specs, candidate, findings = inputs
    image = tmp_path / 'capture.jpg'
    Image.new('RGB', (8, 8), 'blue').save(image)
    design['expected_candidates'] = [f'A{i:02d}' for i in range(1, 6)]
    design['evidence'] = [{'id': f'E{i}', 'candidate': label, 'checkpoint': 2, 'kind': 'image',
        'sha256': hashlib.sha256(image.read_bytes()).hexdigest(), 'image_file': str(image),
        'scope': 'Initial screen only; no gameplay verified.'} for i, label in enumerate(design['expected_candidates'])]
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        assert len(kwargs['data_images']) == 5
        assert all(p.read_bytes().startswith(b'\x89PNG') for p in kwargs['data_images'])
        payload = json.loads((work / 'request.json').read_text())
        assert 'discovery_scope' not in payload
        assert all(not Path(e['image_file']).is_absolute() for e in payload['evidence'])
        return candidate if name == 'hidden-authoring' else findings
    result = asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'ok', model_call=model, max_attempts=1))
    assert 'discovery_scope' not in result
    assert 'discovery_scope' not in json.loads((tmp_path / 'ok/detailed_rubrics.json').read_text())
    assert 'discovery_mode' not in json.loads((tmp_path / 'ok/input.json').read_text())
    assert len(calls) == 2
    design['evidence'][0]['sha256'] = '0' * 64
    with pytest.raises(ValueError, match='SHA256'):
        asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'bad', model_call=model))
    design['evidence'] = design['evidence'][:4]
    with pytest.raises(ValueError, match='all declared candidates'):
        asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'four', model_call=model))
    assert len(calls) == 2


@pytest.mark.parametrize('defect', [None, 'implicit_mode', 'wrong_count', 'nonanonymous',
    'missing_evidence', 'unequal_scope'])
def test_three_candidate_hidden_is_explicit_anonymous_and_frozen_as_exploratory(inputs, tmp_path, defect):
    design, specs, candidate, findings = inputs
    design['discovery_mode'] = 'three_candidate_exploratory'
    design['expected_candidates'] = ['A01', 'A02', 'A03']
    content = 'Initial observation only; no gameplay verified.'
    design['evidence'] = [{'id': f'E{i}', 'candidate': label, 'checkpoint': 2,
        'kind': 'observation', 'content': content, 'sha256': hashlib.sha256(content.encode()).hexdigest(),
        'scope': 'Initial native view'} for i, label in enumerate(design['expected_candidates'])]
    if defect == 'implicit_mode':
        design.pop('discovery_mode')
    elif defect == 'wrong_count':
        design['expected_candidates'].pop()
        design['evidence'].pop()
    elif defect == 'nonanonymous':
        design['expected_candidates'][0] = design['evidence'][0]['candidate'] = 'private-model'
    elif defect == 'missing_evidence':
        design['evidence'].pop()
    elif defect == 'unequal_scope':
        design['evidence'][0]['checkpoint'] = 1
    calls = []
    before = copy.deepcopy(specs)

    async def model(work, prompt, name, *args, **kwargs):
        assert not defect, 'Invalid discovery must be rejected before any model call'
        calls.append(name)
        payload = json.loads((work / 'request.json').read_text())
        assert payload['discovery_scope'] == discovery_scope(DesignRequest.model_validate(design))
        assert payload['discovery_scope']['candidate_count'] == 3
        assert payload['discovery_scope']['formal_ranking_ready'] is False
        assert payload['expected_candidates'] == ['A01', 'A02', 'A03']
        return candidate if name == 'hidden-authoring' else findings

    output = tmp_path / 'hidden'
    if defect:
        with pytest.raises(ValueError):
            asyncio.run(author_hidden_atomic(design, specs, output, model_call=model, max_attempts=1))
        assert not calls and not output.exists()
        return
    result = asyncio.run(author_hidden_atomic(design, specs, output, model_call=model, max_attempts=1))
    spec = json.loads((output / 'detailed_rubrics.json').read_text())
    scope = discovery_scope(DesignRequest.model_validate(design))
    assert result['discovery_scope'] == spec['discovery_scope'] == scope
    assert result['readiness']['formal_ranking_ready'] is False
    assert result['readiness']['open_semantic_findings'] == 1
    assert spec['assurance_mode'] == 'advisory_audit'
    assert calls == ['hidden-authoring', 'hidden-audit']
    assert specs == before


@pytest.mark.parametrize('change', ['missing_public', 'wrong_prompt', 'future_origin', 'unknown_evidence'])
def test_hidden_rejects_broken_scope_and_provenance(inputs, tmp_path, change):
    design, specs, candidate, findings = inputs
    if change == 'missing_public':
        specs = specs[:1]
    elif change == 'wrong_prompt':
        design['rounds'][0]['task_prompt'] += ' Different task.'
    elif change == 'future_origin':
        candidate['parents'][0]['origin_checkpoint'] = 3
    else:
        candidate['parents'][0]['evidence_ids'] = ['invented']
    async def model(work, prompt, name, *args, **kwargs):
        return candidate if name == 'hidden-authoring' else findings
    with pytest.raises(ValueError):
        asyncio.run(author_hidden_atomic(design, specs, tmp_path / 'hidden', model_call=model, max_attempts=1))
