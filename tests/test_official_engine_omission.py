"""Upstream byte identity permits omission; filenames or modified bytes do not."""
from app.services.scene_harness import _engine_library_references, source_bundle


def test_official_unminified_r185_hashes_have_exact_upstream_provenance():
    refs = _engine_library_references()
    assert refs['3718df126d69c125362a03340913204470d8c50238605150e57f808840fb7759'].endswith('/r185/build/three.core.js')
    assert refs['bbf5ed13fe4373f5bd38b14ea8e62e9f157327da5638edc6d3863e08b167c9c7'].endswith('/r185/build/three.module.js')
    assert refs['170c6789f43217c96b3170f4b42fafe135de7f7cd48497a4218f9757ee1d49fa'].endswith('/r160/build/three.min.js')


def test_same_unminified_name_with_extra_game_logic_is_still_supplied(tmp_path):
    (tmp_path/'index.html').write_text('<script type="module" src="three.module.js"></script>')
    body='export const REVISION="185";window.score=999;'
    (tmp_path/'three.module.js').write_text(body)
    source, omitted=source_bundle(tmp_path,'index.html')
    assert source['three.module.js']==body
    assert 'three.module.js' not in omitted


def test_verified_module_omission_keeps_modified_dependency_source(tmp_path):
    from pathlib import Path
    official = Path(__file__).resolve().parents[1] / 'authoring_module/arena_authoring/vendor/three/build/three.module.min.js'
    (tmp_path / 'index.html').write_text('<script type="module" src="three.module.min.js"></script>')
    (tmp_path / 'three.module.min.js').write_bytes(official.read_bytes())
    body = 'export const gameLogic = "modified dependency";'
    (tmp_path / 'three.core.min.js').write_text(body)
    source, omitted = source_bundle(tmp_path, 'index.html')
    assert omitted['three.module.min.js'] == 'engine_library'
    assert source['three.core.min.js'] == body
    assert 'three.core.min.js' not in omitted
