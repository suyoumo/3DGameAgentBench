"""Unit tests for the v2 manifest-binding resolver and batch auto-discovery.

The heavy end-to-end parity check lives in test_compat_v1_v2.py; these tests
exercise the new engine primitives on synthetic trees (no network, no APIs).
"""
import hashlib
import json
from pathlib import Path

import pytest

import audit_goal_progress_v2 as v2


# --------------------------------------------------------------- resolver


def _write_manifest(path, tasks):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'policy': {'harness': 'x+judge'}, 'tasks': tasks}))


def _write_frozen(output, manifest_path):
    output.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    (output / 'frozen-batch.json').write_text(json.dumps({'manifest_sha256': digest}))


def _write_progress(output, finished_at='2026-11-20T00:00:00+00:00'):
    (output / 'progress.json').write_text(json.dumps({
        'status': 'FINISHED', 'finished_at': finished_at, 'started_at': finished_at,
        'tasks': {'T001': {'parents': [{'parent_id': 'C1#1', 'status': 'ERROR'}]}},
    }))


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


def _mini_plan(cutoff):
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
        _write_progress(known, '2026-11-17T00:00:00+00:00')
        # unknown post-cutoff batch (new work -> eligible)
        new_manifest = root / 'manifest-new-v9.json'
        _write_manifest(new_manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                        'specification': {'path': 'specifications/T001.json'}}])
        new_batch = root / 'output-new-v9'
        _write_frozen(new_batch, new_manifest)
        _write_progress(new_batch, '2026-11-19T12:00:00+00:00')
        # unknown pre-cutoff batch (superseded history -> legacy)
        old_manifest = root / 'manifest-old-v2.json'
        _write_manifest(old_manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                        'specification': {'path': 'specifications/T001.json'}}])
        old_batch = root / 'output-old-v2'
        _write_frozen(old_batch, old_manifest)
        _write_progress(old_batch, '2026-11-10T00:00:00+00:00')
        # progress-only dir without frozen-batch.json (fixture-like -> legacy)
        (root / 'output-fixture-v1').mkdir()
        _write_progress(root / 'output-fixture-v1', '2026-11-19T00:00:00+00:00')
        # non-batch directory that must not be scanned at all
        (root / 'specifications').mkdir()

        plan = _mini_plan(cutoff)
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

    def test_eligible_order_is_chronological(self, synthetic, monkeypatch):
        second_manifest = synthetic / 'manifest-new-v10.json'
        _write_manifest(second_manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                           'specification': {'path': 'specifications/T001.json'}}])
        second = synthetic / 'output-new-v10'
        _write_frozen(second, second_manifest)
        _write_progress(second, '2026-11-19T09:00:00+00:00')
        index = dict(v2.MANIFEST_INDEX)
        index[hashlib.sha256(second_manifest.read_bytes()).hexdigest()] = [second_manifest]
        monkeypatch.setattr(v2, 'MANIFEST_INDEX', index)
        result = v2.discover_unknown_batches()
        # chronological application order: v10 finished 09:00 before v9's 12:00
        assert [output.name for output, _ in result['eligible']] == ['output-new-v10', 'output-new-v9']

    def test_unresolvable_manifest_is_legacy_not_crash(self, synthetic):
        broken = synthetic / 'output-broken-v3'
        broken.mkdir()
        (broken / 'frozen-batch.json').write_text(json.dumps({'manifest_sha256': '0' * 64}))
        _write_progress(broken, '2026-11-19T20:00:00+00:00')
        result = v2.discover_unknown_batches()
        entry = next(e for e in result['legacy'] if e['output'] == 'output-broken-v3')
        assert entry['classification'] == 'pre_cutoff_unresolvable_manifest'
        assert 'binding_error' in entry

    def test_no_timestamp_is_never_eligible(self, synthetic, monkeypatch):
        still = synthetic / 'output-still-running-v4'
        still.mkdir()
        manifest = synthetic / 'manifest-still-v4.json'
        _write_manifest(manifest, [{'id': 'T001', 'parent_ids': ['C1#1'],
                                    'specification': {'path': 'specifications/T001.json'}}])
        _write_frozen(still, manifest)
        (still / 'progress.json').write_text(json.dumps(
            {'status': 'RUNNING', 'tasks': {}}))
        index = dict(v2.MANIFEST_INDEX)
        index[hashlib.sha256(manifest.read_bytes()).hexdigest()] = [manifest]
        monkeypatch.setattr(v2, 'MANIFEST_INDEX', index)
        result = v2.discover_unknown_batches()
        entry = next(e for e in result['legacy'] if e['output'] == 'output-still-running-v4')
        assert entry['classification'] == 'unattributed_no_timestamp'
        assert not any(output.name == 'output-still-running-v4' for output, _ in result['eligible'])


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
