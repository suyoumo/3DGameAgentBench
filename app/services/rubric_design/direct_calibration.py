"""Calibrate authored parents independently, retaining the full declared denominator."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from app.services.atomic_scene import UNPLANNABLE_ROUTE_REASONS
from app.services.evidence_groups import calibration_evidence_groups
from app.services.rubric_specification import specification_hash, validate_rubric_specification
from app.services.scene_harness import digest_files, evaluate_scenes, write_json
from app.services.scoring import JudgeUnmeasurable, score_run


def evaluator_hashes():
    root = Path(__file__).resolve().parents[3]
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((root / 'app/services').rglob('*.py'))}


def select_parents(specification, parent_ids):
    """A calibration view, never a new claim that omitted parents have passed."""
    original = validate_rubric_specification(specification)
    if original.get('assurance_mode') != 'advisory_audit':
        raise ValueError('direct calibration requires an explicitly advisory-authored specification')
    rows = original['detailed_rubrics']['rubrics']
    selected = list(parent_ids)
    if not selected or len(set(selected)) != len(selected) or not set(selected) <= {r['criterion_id'] for r in rows}:
        raise ValueError(f'parent not authored or selection not unique: {selected}')
    subset = deepcopy(original)
    subset['detailed_rubrics']['rubrics'] = [r for r in rows if r['criterion_id'] in selected]
    subset['semantic_audit']['rubrics'] = [r for r in subset['semantic_audit']['rubrics'] if r['criterion_id'] in selected]
    subset['joint_audit']['semantic_audit'] = deepcopy(subset['semantic_audit'])
    subset['joint_audit']['checked_parent_ids'] = selected
    subset['publication'] = 'full' if len(original['input']['rubrics']) == len(selected) else 'partial'
    subset['parent_status'] = [r for r in subset.get('parent_status', []) if r['criterion_id'] in selected]
    subset['calibration_selection'] = {
        'source_specification_sha256': specification_hash(original),
        'selected_parent_ids': selected,
        'excluded_parent_ids': [r['id'] for r in original['input']['rubrics'] if r['id'] not in selected],
        'full_input_preserved': True,
        'joint_audit_issues_scope': 'Original full audit retained; findings are not erased by selection.',
    }
    return validate_rubric_specification(subset)


def select_parent(specification, parent_id):
    return select_parents(specification, [parent_id])


def measurement_feedback(results, trials):
    """Route observed limitations without declaring a meaningful requirement invalid.

    A definite failing atom can decide a parent while other atoms remain unmeasured.
    Keep these two facts separate: parent decidability is not atomic coverage.
    """
    feedback = []
    counts = {'PASS': 0, 'FAIL': 0, 'UNKNOWN': 0, 'BLOCKED_ADAPTER': 0}
    for result in results:
        cid = result['criterion_id']
        for row in result.get('diagnostics', []):
            status = row.get('status')
            if status in counts:
                counts[status] += 1
            if status not in {'UNKNOWN', 'BLOCKED_ADAPTER'}:
                continue
            reason = row.get('unknown_reason')
            route = ('evaluator_adapter' if status == 'BLOCKED_ADAPTER' else
                     'rubric_interpretation' if reason == 'unresolved_specification' else
                     'evaluator_route' if reason in UNPLANNABLE_ROUTE_REASONS else
                     'evidence_or_contract_diagnosis')
            feedback.append({'parent_id': cid, 'atom_id': row.get('atom_id'),
                'case_id': row.get('case_id'), 'status': status, 'route': route,
                'reason': row.get('reasoning', ''), 'unknown_reason': reason,
                'criterion_invalid_inferred': False})
    for trial in trials:
        if trial['status'] == 'CALIBRATION_NOT_SCORED':
            feedback.append({'parent_id': trial['parent_id'], 'atom_id': None,
                'case_id': None, 'status': 'NOT_SCORED',
                'route': 'infrastructure' if trial.get('infrastructure_blocker') else 'execution_diagnosis',
                'reason': trial['error'], 'criterion_invalid_inferred': False})
    return {'case_status_counts': counts, 'findings': feedback,
        'policy': 'Check prompt/parent/atom equivalence first. Preserve meaningful requirements; repair evaluator routes or evidence capabilities when those cause the gap. UNKNOWN alone never proves a bad rubric.'}


def calibration_repair_feedback(directory, spec, source, entry, source_hashes):
    """Bind prior diagnostic prose to this exact source/spec, never reuse scores."""
    directory = Path(directory).resolve()
    files = {}
    for name in ('calibration-input.json', 'result.json', 'trials.json'):
        raw = (directory / name).read_bytes()
        files[name] = {'sha256': hashlib.sha256(raw).hexdigest(),
                       'value': json.loads(raw)}
    prior = files['calibration-input.json']['value']
    report = files['result.json']['value']
    trials = files['trials.json']['value']
    digest = specification_hash(spec)
    if (Path(prior['source']).resolve() != source or prior['entry'] != entry
            or prior['source_hashes'] != source_hashes
            or specification_hash(validate_rubric_specification(prior['specification'])) != digest
            or report.get('source_specification_sha256') != digest):
        raise ValueError('feedback source/entry/specification differs from current calibration')
    if (report.get('status') != 'CALIBRATION_REPORT'
            or report.get('source_unchanged') is not True
            or report.get('evaluator_unchanged') is not True
            or not prior.get('evaluator_code_sha256')
            or report.get('evaluator_code_sha256') != prior['evaluator_code_sha256']
            or report.get('judge_harness') != prior.get('harness')
            or report.get('progress_harness') != prior.get('harness')
            or report.get('trials') != trials
            or report.get('selected_parent_ids') != prior['selected_parent_ids']):
        raise ValueError('feedback report lacks consistent unchanged input/trial provenance')
    ids = [r['id'] for r in spec['input']['rubrics']]
    selected = prior['selected_parent_ids']
    trial_ids = [t['parent_id'] for t in trials]
    if (not selected or len(set(selected)) != len(selected) or not set(selected) <= set(ids)
            or len(set(trial_ids)) != len(trial_ids) or not set(trial_ids) <= set(selected)
            or report.get('full_declared_parent_ids') != ids
            or [r['criterion_id'] for r in report['results']] != ids):
        raise ValueError('feedback parent/trial scope is inconsistent')
    results = {r['criterion_id']: r for r in report['results']}
    native = []
    for trial in trials:
        cid = trial['parent_id']
        if trial['status'] == 'NATIVE_RESULT':
            if trial.get('result') != results[cid] or trial['result'].get('criterion_id') != cid:
                raise ValueError('feedback native trial differs from reported result')
            native.append(trial['result'])
        elif trial['status'] != 'CALIBRATION_NOT_SCORED' or trial.get('game_failure') is not False:
            raise ValueError('feedback trial has unsupported status or failure attribution')
    if (report.get('native_result_parents') != len(native)
            or any(r.get('evidence_type') != 'spec_unavailable' for cid, r in results.items()
                   if cid not in {r['criterion_id'] for r in native})):
        raise ValueError('feedback report contains results without native trial binding')
    findings = measurement_feedback(native, trials)['findings']
    # Actual failing observations can guide a fresh route, but are not new evidence.
    for result in native:
        for row in result.get('diagnostics', []):
            if row.get('status') == 'FAIL':
                findings.append({'parent_id': result['criterion_id'], 'atom_id': row.get('atom_id'),
                    'case_id': row.get('case_id'), 'status': 'FAIL', 'route': 'prior_observed_violation',
                    'reason': row.get('reasoning', ''), 'criterion_invalid_inferred': False})
    provenance = {'directory': str(directory),
        'files': {name: {'file': str(directory / name), 'sha256': data['sha256']}
                  for name, data in files.items()},
        'source_specification_sha256': digest,
        'evaluator_code_sha256': prior['evaluator_code_sha256'],
        'judge_harness': report['judge_harness'], 'progress_harness': report['progress_harness'],
        'policy': 'Prior diagnostics only; fresh source inspection and evidence required. No prior verdict reused.'}
    return findings, provenance


async def calibrate_authored(specification, *, source, entry, destination, parent_ids=None,
                            harness_id='codex+gpt-6-astra', timeout=1500, max_attempts=2,
                            evaluator=None, group_size=3, record_video=True, feedback_from=None):
    spec = validate_rubric_specification(specification)
    if spec.get('assurance_mode') != 'advisory_audit':
        raise ValueError('expected the direct authoring advisory protocol')
    source, destination = Path(source).resolve(), Path(destination).resolve()
    entry_path = (source / entry).resolve()
    if not entry_path.is_relative_to(source) or not entry_path.is_file():
        raise ValueError('entry must exist inside the original serving root')
    ids = [r['criterion_id'] for r in spec['detailed_rubrics']['rubrics']]
    selected = ids if parent_ids is None else list(parent_ids)
    if not selected or len(selected) != len(set(selected)) or not set(selected) <= set(ids):
        raise ValueError('select unique existing authored parents')
    if timeout < 1 or max_attempts < 1:
        raise ValueError('timeout and max_attempts must be positive')
    if type(group_size) is not int or not 1 <= group_size <= 4:
        raise ValueError('group_size must be an integer from 1 to 4')
    evidence_groups = calibration_evidence_groups(spec, selected, group_size)
    source_hashes = digest_files(source)
    code_hashes = evaluator_hashes()
    prior_findings, feedback_provenance = [], None
    if feedback_from is not None:
        prior_findings, feedback_provenance = calibration_repair_feedback(
            feedback_from, spec, source, entry, source_hashes)
    destination.mkdir(parents=True, exist_ok=False)
    criteria = [{'id': r['id'], 'description': r['text'], 'weight': r.get('weight')}
                for r in spec['input']['rubrics']]
    write_json(destination / 'calibration-input.json', {
        'specification': spec, 'source': str(source), 'entry': entry,
        'source_hashes': source_hashes, 'selected_parent_ids': selected,
        'evaluator_code_sha256': code_hashes,
        'excluded_parent_ids': [cid for cid in ids if cid not in selected],
        'harness': harness_id, 'formal_ranking_ready': False,
        'group_size': group_size, 'evidence_groups': evidence_groups, 'record_video': record_video,
        **({'repair_feedback_source': feedback_provenance} if feedback_provenance else {}),
    })
    evaluate = evaluator or evaluate_scenes
    results, trials, group_failures = [], [], []
    blocker = None

    def infrastructure_blocker(error, parent_ids):
        if isinstance(error, JudgeUnmeasurable) and not error.retryable:
            return {'kind': error.kind, 'detail': str(error), 'parent_ids': parent_ids,
                    'game_failure': False, 'immediate_retry': False}
        return None

    async def progress(event):
        event = {'at': datetime.now(timezone.utc).isoformat(), **event}
        write_json(destination / 'status.json', event)
        with (destination / 'progress.jsonl').open('a') as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + '\n')

    async def evaluate_group(group, folder, attempts):
        if digest_files(source) != source_hashes or evaluator_hashes() != code_hashes:
            raise ValueError('original game or evaluator code changed before calibration')
        view = select_parents(spec, group)
        write_json(folder / 'specification.json', view)
        rows, evidence = await evaluate(
            source=source, entry=entry, criteria=criteria, prompt=spec['input']['task_prompt'],
            destination=folder / 'evidence', harness_id=harness_id, timeout=timeout,
            max_attempts=attempts, record_video=record_video, rubric_specification=view,
            on_step=progress,
            **({'initial_repair_feedback': [{'source': 'prior_calibration_diagnostics',
                'provenance': feedback_provenance,
                'findings': [deepcopy(f) for f in prior_findings if f['parent_id'] in group]}]}
               if feedback_provenance else {}))
        if digest_files(source) != source_hashes or evaluator_hashes() != code_hashes:
            raise ValueError('original game or evaluator code changed during calibration')
        if not isinstance(rows, list) or any(not isinstance(r, dict)
                or not isinstance(r.get('criterion_id'), str) for r in rows):
            raise ValueError('malformed native evaluator rows')
        matches = [r for r in rows if r['criterion_id'] in group]
        if (any(type(r.get('passed')) is not bool or r.get('evidence_type') not in
                {'scene_harness', 'undiscover', 'spec_unavailable', 'adapter_withheld'} for r in matches)
                or len(matches) != len(group)
                or {r['criterion_id'] for r in matches} != set(group)):
            raise ValueError('native evaluator must return exactly one valid result per selected parent')
        return {r['criterion_id']: r for r in matches}, evidence

    shared = {}
    starts = {g['parent_ids'][0]: g['parent_ids'] for g in evidence_groups}
    for index, cid in enumerate(selected, 1):
        if cid in starts:
            group = starts[cid]
            if len(group) > 1:
                folder = destination / f'group-{index:03d}'
                folder.mkdir()
                await progress({'action': 'calibrating_group', 'parent_ids': group,
                                'index': index, 'total': len(selected)})
                try:
                    group_rows, evidence = await evaluate_group(group, folder, max_attempts)
                    shared.update({key: (value, evidence) for key, value in group_rows.items()})
                except Exception as error:
                    blocker = infrastructure_blocker(error, group)
                    failure = {'parent_ids': group, 'error': f'{type(error).__name__}: {error}',
                               'game_failure': False,
                               'fallback': 'stop_infrastructure' if blocker else 'isolated_parents'}
                    group_failures.append(failure)
                    write_json(folder / 'failure.json', failure)
                    if blocker:
                        break
        folder = destination / f'parent-{index:03d}'
        folder.mkdir()
        view = select_parent(spec, cid)
        write_json(folder / 'specification.json', view)
        try:
            if digest_files(source) != source_hashes or evaluator_hashes() != code_hashes:
                raise ValueError('original game or evaluator code changed before calibration')
            await progress({'action': 'calibrating_parent', 'parent_id': cid, 'index': index, 'total': len(selected)})
            if cid in shared:
                result, evidence = shared[cid]
            else:
                rows, evidence = await evaluate_group([cid], folder, max_attempts)
                result = rows[cid]
            results.append(result)
            trial = {'parent_id': cid, 'status': 'NATIVE_RESULT', 'evidence': evidence,
                     'result': result, 'shared_collection': cid in shared,
                     'game_failure_inferred_from_evaluator_error': False}
        except Exception as error:
            blocker = infrastructure_blocker(error, [cid])
            trial = {'parent_id': cid, 'status': 'CALIBRATION_NOT_SCORED',
                     'error': f'{type(error).__name__}: {error}', 'game_failure': False}
            if blocker:
                trial['infrastructure_blocker'] = blocker
        trials.append(trial)
        write_json(folder / 'trial.json', trial)
        write_json(destination / 'trials.json', trials)
        # A changed original invalidates the common source condition; do not keep evaluating it.
        if blocker or digest_files(source) != source_hashes or evaluator_hashes() != code_hashes:
            break
    unchanged = digest_files(source) == source_hashes and evaluator_hashes() == code_hashes
    if not unchanged:
        # Keep captured trials, but do not combine results under a changed source/code condition.
        results = []
    declared = {r['criterion_id']: r for r in results}
    full_results = [declared.get(c['id'], {'criterion_id': c['id'], 'passed': False,
        'evidence_type': 'spec_unavailable', 'failure_category': 'incomplete',
        'judge_reasoning': 'No native result for this parent: not selected or calibration failed.'})
        for c in criteria]
    score, _ = score_run(criteria, full_results, rubric_specification=spec)
    feedback = measurement_feedback(results, trials)
    if blocker and not any(t.get('infrastructure_blocker') for t in trials):
        feedback['findings'].append({'parent_ids': blocker['parent_ids'], 'status': 'NOT_SCORED',
            'route': 'infrastructure', 'reason': blocker['detail'], 'criterion_invalid_inferred': False})
    parent_decided = (all(r.get('evidence_type') == 'scene_harness' for r in results)
                      and len(results) == len(selected))
    atomic_complete = (parent_decided and not feedback['findings'])
    execution_status = ('changed_input' if not unchanged else 'blocked_infrastructure' if blocker else
                        'no_native_result' if not results else
                        'measured' if atomic_complete else 'measured_with_gaps')
    artifact = {'judge_harness': harness_id, 'progress_harness': harness_id,
        'status': 'CALIBRATION_REPORT' if unchanged else 'CHANGED_INPUT_NOT_SCORED',
        'execution_status': execution_status, 'infrastructure_blocker': blocker,
        'source_specification_sha256': specification_hash(spec), 'evaluator_code_sha256': code_hashes,
        'selected_parent_ids': selected, 'full_declared_parent_ids': [c['id'] for c in criteria],
        'native_result_parents': len(results),
        'execution_finished': not blocker and len(trials) == len(selected),
        'parents_without_native_result': [cid for cid in selected if cid not in declared],
        'all_selected_parents_decided': parent_decided,
        'all_selected_measured': atomic_complete,
        'measurement_feedback': feedback,
        'formal_ranking_ready': False, 'scoring': score.as_metrics(),
        'score_bounds': {'lower': score.passed / score.declared,
                         'upper': (score.passed + score.declared - score.judged) / score.declared},
        'results': full_results, 'trials': trials,
        'group_size': group_size, 'evidence_groups': evidence_groups,
        'group_failures': group_failures, 'record_video': record_video,
        'source_unchanged': digest_files(source) == source_hashes,
        'evaluator_unchanged': evaluator_hashes() == code_hashes,
        'note': 'Native calibration; failures and unselected parents retain the full denominator. Bounds use parent counts; direct authoring assigns equal parent weights.'}
    if 'evaluation_scope' in spec:
        artifact['evaluation_scope'] = deepcopy(spec['evaluation_scope'])
    write_json(destination / 'result.json', artifact)
    await progress({'action': execution_status, 'detail': 'Calibration trials archived; inspect coverage and failures, not status alone.'})
    return artifact
