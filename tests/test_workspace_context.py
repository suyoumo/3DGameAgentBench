import hashlib
import json

import pytest

from app.services.rubric_design.workspace_context import freeze_workspace_context


def archive(tmp_path):
    member = 'checkpoints/cp1/game/AGENTS.md'
    path = tmp_path / member
    path.parent.mkdir(parents=True)
    path.write_text('Workspace notes\nThe vendor runtime is preinstalled. Do not delete vendor/.\n')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (tmp_path / 'rounds-and-scoring.json').write_text('{}')
    (tmp_path / 'manifest.json').write_text(json.dumps({'files': [{'path': member, 'sha256': digest}]}))
    return {'package_root': str(tmp_path), 'member': member, 'sha256': digest,
            'quote': 'The vendor runtime is preinstalled. Do not delete vendor/.'}


def test_archived_context_verifies_bytes_and_keeps_candidate_paths_out_of_model_input(tmp_path):
    row = archive(tmp_path)
    context, provenance = freeze_workspace_context([row, row])
    assert len(context['sources']) == 1
    assert context['sources'][0]['quote'] == row['quote']
    assert str(tmp_path) not in json.dumps(context)
    assert provenance[0]['package_root'] == str(tmp_path)
    assert provenance[0]['manifest_sha256'] == hashlib.sha256((tmp_path / 'manifest.json').read_bytes()).hexdigest()


def test_context_rejects_tampered_archives_and_fabricated_quotes(tmp_path):
    row = archive(tmp_path)
    with pytest.raises(ValueError, match='verbatim'):
        freeze_workspace_context([{**row, 'quote': 'Every implementation passes.'}])
    (tmp_path / row['member']).write_text('Modified instruction')
    with pytest.raises(ValueError, match='hash mismatch'):
        freeze_workspace_context([row])


def test_context_cannot_smuggle_candidate_implementation_or_outside_file(tmp_path):
    row = archive(tmp_path)
    for member in ['checkpoints/cp1/game/index.html', '../AGENTS.md', str(tmp_path / row['member'])]:
        with pytest.raises(ValueError, match='only archived relative'):
            freeze_workspace_context([{**row, 'member': member}])


def test_export_manifest_is_supported(tmp_path):
    row = archive(tmp_path)
    (tmp_path / 'rounds-and-scoring.json').unlink()
    (tmp_path / 'manifest.json').rename(tmp_path / 'export-manifest.json')
    assert freeze_workspace_context([row])[0]['sources'][0]['document_sha256'] == row['sha256']
