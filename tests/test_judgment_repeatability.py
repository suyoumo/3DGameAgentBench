import asyncio
import copy
import hashlib
import json

import pytest

from app.services.judgment_repeatability import _agreement, _lower_bound, repeat_judgment, summarize_repeats
from app.services.rubric_specification import specification_hash
from app.services.scene_harness import InvalidAttempt, digest_files, write_json
from app.services.scene_recovery import _file_hashes, validate_completed_capture, validate_recovery
from test_scene_recovery import captured
from test_atomic_scene import verdict


@pytest.fixture
def completed(captured):
    work, options = captured
    (work / 'invalid.json').unlink()
    write_json(work / 'cleanup.json', {'cleanup_errors': []})
    runtime = json.loads((work / 'runtime.json').read_text())
    for row in runtime:
        row['cleanup_errors'] = []
    write_json(work / 'runtime.json', runtime)
    write_json(work / 'judgment.json', {'old_answer': 'must not enter independent repetition'})
    write_json(work / 'result.json', {'results': [{'old_answer': 'not ground truth'}],
        'source_sha256': digest_files(work / 'source'), 'game_sha256': digest_files(work / 'game'),
        'rubric_specification_sha256': specification_hash(options['rubric_specification'])})
    return work, options


def test_completed_evidence_has_a_separate_admission_without_relaxing_recovery(completed):
    work, options = completed
    validate_completed_capture(work, **options)
    with pytest.raises(InvalidAttempt, match='first judgment'):
        validate_recovery(work, **options)
    with pytest.raises(TypeError):
        validate_recovery(work, completed=True, **options)


def test_repetitions_have_fresh_contexts_no_repair_retries_and_preserve_failed_run(completed, tmp_path):
    original, options = completed
    before = _file_hashes(original)
    calls = []

    async def model(work, prompt, name, harness, timeout):
        calls.append(work)
        assert harness == json.loads((original / 'request.json').read_text())['judge_harness']
        assert not (work / 'judgment.json').exists()
        assert not (work / 'result.json').exists()
        assert not (work / 'judgment-attempts').exists()
        answer = verdict(options['rubric_specification'])
        answer['scenarios'][0]['checks'][0]['evidence_refs'][0]['event_index'] = 2
        if len(calls) == 1:
            answer['scenarios'][0]['checks'][0]['evidence_refs'] = []
        return answer

    output = tmp_path / 'repeated'
    report = asyncio.run(repeat_judgment(original, output, model_call=model))
    assert len(calls) == len(set(calls)) == 3
    assert report['run_status_counts'] == {'run_error': 1, 'judged': 2}
    assert report['cases'][0]['states'] == ['RUN_ERROR', 'PASS', 'PASS']
    assert report['cases'][0]['valid_pf_agreement_descriptive'] == pytest.approx(1/3)
    assert report['cases'][0]['disjoint_pair_count'] == 1
    assert report['cases'][0]['per_case_one_sided_95_lower_bound'] == 0
    assert _file_hashes(original) == before
    assert json.loads((output / 'experiment.json').read_text())['baseline_result_used_as_ground_truth'] is False


@pytest.mark.parametrize('call_fails', [False, True])
def test_evaluator_change_during_final_call_rejects_completed_report(completed, tmp_path, monkeypatch, call_fails):
    original, options = completed
    evaluator = tmp_path / 'evaluator'
    evaluator.mkdir()
    code = evaluator / 'judge.py'
    code.write_text('original evaluator')
    monkeypatch.setattr('app.services.judgment_repeatability._code_hashes',
        lambda: {'judge.py': hashlib.sha256(code.read_bytes()).hexdigest()})
    calls = 0

    async def model(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            code.write_text('changed during final call')
            if call_fails:
                raise RuntimeError('final model call failed')
        answer = verdict(options['rubric_specification'])
        answer['scenarios'][0]['checks'][0]['evidence_refs'][0]['event_index'] = 2
        return answer

    output = tmp_path / 'repeated'
    with pytest.raises(InvalidAttempt, match='evaluator changed during repeated judgment'):
        asyncio.run(repeat_judgment(original, output, repeats=2, model_call=model))
    assert calls == 2
    assert json.loads((output / 'report.json').read_text())['completed_runs'] == 1
    assert not (output / 'repeat-002' / 'repeat.json').exists()


@pytest.mark.parametrize('path', ['runtime.json', 'screenshots/2.png'])
def test_original_evidence_change_during_final_call_rejects_completed_report(completed, tmp_path, path):
    original, options = completed
    calls = 0

    async def model(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            evidence = original / path
            evidence.write_bytes(evidence.read_bytes() + b'changed during final call')
        answer = verdict(options['rubric_specification'])
        answer['scenarios'][0]['checks'][0]['evidence_refs'][0]['event_index'] = 2
        return answer

    output = tmp_path / 'repeated'
    with pytest.raises(InvalidAttempt, match='original evidence changed during repeated judgment'):
        asyncio.run(repeat_judgment(original, output, repeats=2, model_call=model))
    assert calls == 2
    assert json.loads((output / 'report.json').read_text())['completed_runs'] == 1
    assert not (output / 'repeat-002' / 'repeat.json').exists()


@pytest.mark.parametrize('field', ['source_sha256', 'game_sha256', 'rubric_specification_sha256'])
def test_unbound_completed_results_are_rejected_before_remote_call(completed, tmp_path, field):
    original, _ = completed
    result = json.loads((original / 'result.json').read_text())
    result[field] = 'changed'
    write_json(original / 'result.json', result)

    async def forbidden(*args):
        pytest.fail('No model call may use unbound captured evidence')

    with pytest.raises(InvalidAttempt, match='does not bind'):
        asyncio.run(repeat_judgment(original, tmp_path / 'rejected', model_call=forbidden))


def test_stable_unknown_is_not_valid_agreement_and_three_runs_do_not_prove_95_percent():
    unknown = _agreement(['UNKNOWN'] * 3)
    assert unknown['all_state_agreement_descriptive'] == 1
    assert unknown['valid_pf_agreement_descriptive'] == 0
    assert unknown['per_case_one_sided_95_lower_bound'] == 0
    unanimous = _agreement(['PASS'] * 3)
    assert unanimous['disjoint_pair_count'] == 1
    assert unanimous['per_case_one_sided_95_lower_bound'] == pytest.approx(.05)
    assert _lower_bound(59, 59) > .95
    assert _lower_bound(58, 58) < .95


def test_failed_case_cannot_hide_unmeasured_cases_of_the_same_atom():
    expected = [{'criterion_id': 'P', 'atom_id': 'A', 'case_id': x} for x in ('one', 'two')]
    diagnostics = [{**expected[0], 'status': 'FAIL'}, {**expected[1], 'status': 'UNKNOWN'}]
    runs = [{'status': 'judged', 'results': [{'diagnostics': copy.deepcopy(diagnostics)}]} for _ in range(3)]
    report = summarize_repeats(expected, runs)
    assert report['atoms'][0]['all_cases_decided_by_run'] == [False] * 3
    assert report['cases'][1]['valid_pf_agreement_descriptive'] == 0
    assert report['accuracy_assessed'] is report['full_pipeline_repeatability_assessed'] is False


def test_new_judge_condition_preserves_archived_evidence_and_separates_identity(completed, tmp_path):
    original, options = completed
    before = _file_hashes(original)
    source_request = json.loads((original / 'request.json').read_text())
    actual = 'codex+gpt-6.1-sol'
    calls = []

    async def model(work, prompt, name, harness, timeout):
        calls.append(harness)
        assert json.loads((work / 'request.json').read_text()) == source_request
        answer = verdict(options['rubric_specification'])
        answer['scenarios'][0]['checks'][0]['evidence_refs'][0]['event_index'] = 2
        return answer

    output = tmp_path / 'sol-repeated'
    report = asyncio.run(repeat_judgment(original, output, repeats=2,
        harness_id=actual, model_call=model))
    assert calls == [actual, actual]
    assert _file_hashes(original) == before
    documents = [report, json.loads((output / 'experiment.json').read_text())]
    for directory in output.glob('repeat-*'):
        documents += [json.loads((directory / name).read_text()) for name in ('repeat.json', 'result.json')]
    for document in documents:
        assert document['judge_harness'] == actual
        assert document['source_judge_harness'] == source_request['judge_harness']
        assert document['condition_matches_capture'] is False
    assert report['accuracy_assessed'] is False


@pytest.mark.parametrize('selected_harness', [None, 'codex+gpt-6.1-sol'])
def test_repeat_cli_forwards_default_astra_and_explicit_harness(tmp_path, monkeypatch, selected_harness):
    from scripts import repeat_atomic_judgment as script

    async def repeat(source, output, **options):
        assert source == tmp_path / 'capture' and output == tmp_path / 'repeat'
        assert options['harness_id'] == (selected_harness or 'codex+gpt-6-astra')
        return {'mode': 'fixed_evidence', 'planned_runs': 3, 'completed_runs': 3,
                'run_status_counts': {'judged': 3}, 'notice': 'diagnostic'}

    argv = ['repeat_atomic_judgment.py', '--attempt', str(tmp_path / 'capture'),
            '--output', str(tmp_path / 'repeat')]
    if selected_harness is not None:
        argv.extend(['--harness', selected_harness])
    monkeypatch.setattr(script, 'repeat_judgment', repeat)
    monkeypatch.setattr('sys.argv', argv)
    script.main()


def test_majority_arbitration_recovers_a_split_check():
    """PASS / FAIL split plus a third PASS becomes PASS by majority; ties stay UNKNOWN."""
    from app.services.scene_repeat import _majority

    slot = lambda status: {"status": status}
    assert _majority([slot("PASS"), slot("FAIL"), slot("PASS")]) == "PASS"
    assert _majority([slot("PASS"), slot("FAIL"), slot("FAIL")]) == "FAIL"
    assert _majority([slot("PASS"), slot("FAIL")]) is None           # no third vote, no majority
    assert _majority([slot("PASS"), slot("FAIL"), None]) is None     # lost slot is not a vote
    assert _majority([slot("PASS"), slot("UNKNOWN"), slot("UNKNOWN")]) == "UNKNOWN"
    assert _majority([slot("PASS"), slot("PASS")]) == "PASS"         # plain agreement still works
