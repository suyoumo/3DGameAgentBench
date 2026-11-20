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


def _repository_core():
    from pathlib import Path
    from app.services.scene_source import REPOSITORY_ENGINES
    return (Path(__file__).resolve().parents[1] / REPOSITORY_ENGINES[0]).read_text(encoding='utf-8')


def test_shim_inlined_repository_engine_is_replaced_by_its_exact_slice_marker():
    import hashlib
    from app.services.scene_harness import project_source_for_model
    core = _repository_core()
    body = core[:core.rindex('export{')]  # classic-script conversion strips the module export
    html = ('<script data-operator-offline-shim="fixture">window.THREE=(function(){\n' + body
            + '\nreturn {};})();</script>\n<script>window.score = 0;</script>')
    projected, projections = project_source_for_model({'index.html': html})
    [region] = projections['verified_library_regions']
    assert projected['index.html'] == html.replace(body, region['marker'])
    assert region['marker'] == f"__ARENA_VERIFIED_LIBRARY_SHA256_{hashlib.sha256(body.encode()).hexdigest()}__"
    assert region['verification'] == 'exact_repository_engine_slice'
    assert region['reference_sha256'] == hashlib.sha256(core.encode()).hexdigest()
    offset, length, origin = region['byte_offset'], region['byte_length'], region['reference_byte_offset']
    assert html.encode()[offset:offset + length] == core.encode()[origin:origin + length]


def test_edited_short_or_reformatted_engine_copies_keep_every_unverified_character():
    from app.services.scene_harness import project_source_for_model
    from app.services.scene_source import ENGINE_SLICE_MIN_CHARACTERS
    core = _repository_core()
    edit = '\n/* edit */window.THREE_PATCHED = 1;\n'
    middle = len(core) // 2
    projected, projections = project_source_for_model({'game.js': core[:middle] + edit + core[middle:]})
    first, second = projections['verified_library_regions']
    assert projected['game.js'] == first['marker'] + edit + second['marker']
    assert (first['byte_length'], second['reference_byte_offset']) == (middle, middle)
    short = core[:ENGINE_SLICE_MIN_CHARACTERS - 1]
    reformatted = core.replace(';', ';\n')
    for text in (short, reformatted):
        projected, projections = project_source_for_model({'game.js': text})
        assert projected == {'game.js': text} and 'verified_library_regions' not in projections


def test_reproduced_engine_reformat_is_omitted_only_with_its_exact_bytes(monkeypatch):
    import hashlib
    from app.services.scene_source import project_verified_library_regions
    reprint = 'console.warn("fixture"), (function(t, e) {\n  e(t.THREE = {});\n})(this, (function(t) {\n  t.REVISION = "160";\n}));\n'
    record = {'sha256': hashlib.sha256(reprint.encode()).hexdigest(), 'bytes': len(reprint), 'characters': len(reprint),
              'candidate_prefix': reprint[:20], 'candidate_suffix': reprint[-20:], 'package': 'three@fixture',
              'reference': 'independently-verified-fixture', 'verification': 'exact_independently_reproduced_library_transform',
              'inputs': [{'sha256': '0' * 64}], 'build': {'esbuild_version': '0.25.12', 'command': 'esbuild three.min.js'},
              'notice': 'Reproducible reformatting, not upstream bytes.'}
    monkeypatch.setattr('app.services.scene_source.verified_vendor_manifest',
                        lambda: {'embedded_regions': [], 'derived_regions': [record]})
    glue = ';if(globalThis.THREE?.DefaultLoadingManager)globalThis.__arenaOffline.install(globalThis.THREE.DefaultLoadingManager);\n'
    html = '<script data-operator-offline-shim="offline-file-url-v3">/* shim */</script>\n<script>\n' + reprint + glue + '</script>'
    projected, [proof] = project_verified_library_regions({'index.html': html})
    assert projected['index.html'] == html.replace(reprint, proof['marker'])
    assert {key: proof[key] for key in ('build', 'inputs', 'notice')} == {key: record[key] for key in ('build', 'inputs', 'notice')}
    modified = html.replace('"160"', '"161"')
    assert project_verified_library_regions({'index.html': modified}) == ({'index.html': modified}, [])
