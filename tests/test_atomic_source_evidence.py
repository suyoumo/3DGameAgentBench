import copy
import hashlib
import json
from pathlib import Path
import runpy

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_harness import InvalidAttempt, Plan

fixtures = runpy.run_path(str(Path(__file__).with_name('test_atomic_scene.py')))


def source_case(tmp_path):
    (tmp_path / 'source').mkdir()
    text = '<script src="assets/_shared/three/build/three.min.js"></script>'
    (tmp_path / 'source/index.html').write_text(text)
    (tmp_path / 'request.json').write_text(json.dumps({'entry': 'index.html'}))
    spec = fixtures['specification']()
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['contract']['evidence'] = [{'kind': 'source', 'requirement': 'Original ordinary script tag'}]
    raw = fixtures['verdict'](spec)
    ref = {'kind': 'source', 'path': 'index.html', 'sha256': hashlib.sha256(text.encode()).hexdigest(),
           'quote': text}
    raw['scenarios'][0]['checks'][0]['evidence_refs'] = [ref]
    return spec, raw


def evaluate(spec, raw, tmp_path):
    return aggregate_atomic(Plan.model_validate(fixtures['candidate'](spec)), raw,
        fixtures['criteria'](spec), spec, fixtures['records'](), tmp_path)


def test_static_contract_uses_verified_original_source_without_fake_runtime_field(tmp_path):
    spec, raw = source_case(tmp_path)
    row = evaluate(spec, raw, tmp_path)[0]
    assert row['passed']
    assert row['diagnostics'][0]['evidence_refs'][0]['kind'] == 'source'


@pytest.mark.parametrize('defect', ['hash', 'quote', 'outside', 'generated', 'omitted'])
def test_fabricated_or_unprovided_source_reference_is_rejected(tmp_path, defect):
    spec, raw = source_case(tmp_path)
    ref = raw['scenarios'][0]['checks'][0]['evidence_refs'][0]
    if defect == 'hash': ref['sha256'] = '0' * 64
    if defect == 'quote': ref['quote'] = 'fabricated source'
    if defect == 'outside': ref['path'] = '../secret.txt'
    if defect == 'generated':
        (tmp_path / 'game').mkdir()
        (tmp_path / 'game/index.html').write_text('generated adapter')
        ref.update(path='../game/index.html', quote='generated adapter')
    if defect == 'omitted':
        (tmp_path / 'source/unreferenced.html').write_text('unprovided code')
        ref.update(path='unreferenced.html', quote='unprovided code',
                   sha256=hashlib.sha256(b'unprovided code').hexdigest())
    with pytest.raises(InvalidAttempt, match='supplied original source'):
        evaluate(spec, raw, tmp_path)


@pytest.mark.parametrize('defect', ['not_authorized', 'runtime', 'visual', 'temporal'])
def test_source_does_not_replace_behavior_or_visual_measurement(tmp_path, defect):
    spec, raw = source_case(tmp_path)
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    if defect == 'not_authorized': atom['contract']['evidence'] = [{'kind': 'state', 'requirement': 'count'}]
    if defect == 'runtime': atom['contract']['evidence'].append({'kind': 'state', 'requirement': 'actual moving position'})
    if defect == 'visual': atom['dimension'] = 'VISUAL'
    if defect == 'temporal': atom['template']['throughout'] = True
    with pytest.raises(InvalidAttempt, match='unsupported PASS'):
        evaluate(spec, raw, tmp_path)
