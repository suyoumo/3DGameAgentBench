import asyncio
from copy import deepcopy
import hashlib
import json

import pytest

from app.services.scene_harness import (
    invoke_json, project_source_for_judge, project_source_for_model, source_bundle,
)
from app.services.scene_payload import compact_request_material, restore_request_material
from app.services.scene_source import (
    is_offline_node_tool, project_verified_library_regions, remove_source_display_labels, restore_embedded_source_files,
    share_embedded_source_files,
)


def request_material():
    source = {"task_prompt": "完整需求与历史约束\n" * 1000, "typed": [True, 1, 1.0, None],
              "$same_value_as": "literal original key"}
    return {"request.json": {"task_prompt": source["task_prompt"], "rubric_specification": {
        "input": source, "review_origin": {"original_full_request": deepcopy(source),
                                         "parents": [{"atom": "complete original obligation"}]}}},
        "source_files": {"index.html": "unchanged"}}


def test_request_aliases_roundtrip_all_values_without_mutating_original():
    original = request_material()
    before = deepcopy(original)
    packed = compact_request_material(original)
    assert packed["request_value_aliases"]["reference_key"] == "$same_value_as_"
    assert "request_text_aliases" in packed
    assert restore_request_material(json.loads(json.dumps(packed))) == original == before
    assert compact_request_material(packed) is packed
    assert len(json.dumps(packed)) < len(json.dumps(original)) / 2


def test_legacy_request_text_alias_decodes_without_new_metadata():
    original = request_material()
    del original["request.json"]["rubric_specification"]["review_origin"]
    packed = compact_request_material(original)
    assert "request_value_aliases" not in packed
    assert restore_request_material(packed) == original


@pytest.mark.parametrize("defect", ["target", "hash", "marker", "cycle", "missing", "extra_ref", "text"])
def test_request_aliases_fail_closed_on_modified_or_unsupported_references(defect):
    packed = compact_request_material(request_material())
    metadata = packed["request_value_aliases"]
    if defect == "target":
        packed["request.json"]["rubric_specification"]["input"]["task_prompt"] += "changed"
    elif defect == "hash":
        metadata["references"][0]["sha256"] = "0" * 64
    elif defect == "marker":
        packed["request.json"]["rubric_specification"]["review_origin"]["original_full_request"] = {}
    elif defect == "cycle":
        metadata["references"][0]["target"] = metadata["references"][0]["at"]
    elif defect == "missing":
        del packed["request.json"]["rubric_specification"]["input"]
    elif defect == "extra_ref":
        metadata["references"].append(dict(metadata["references"][0]))
    else:
        packed["request_text_aliases"]["task_prompt"] = "other"
    with pytest.raises(ValueError):
        restore_request_material(packed)


def test_similar_request_values_and_existing_metadata_are_not_replaced():
    original = request_material()
    original["request.json"]["rubric_specification"]["review_origin"]["original_full_request"]["typed"][0] = 1
    assert "request_value_aliases" not in compact_request_material(original)
    original["request_value_aliases"] = {"literal": "not ours"}
    assert compact_request_material(original)["request_value_aliases"] == original["request_value_aliases"]


def test_embedded_complete_files_use_original_utf8_offsets_and_preserve_crlf(tmp_path):
    code = "window.场景 = '原始';\r\n" * 100
    prefix = "<html>前缀\r\n<script>"
    original = {"index.html": prefix + code + "</script></html>", "game.js": code,
                "modified.js": code[:-1] + "x", "partial.js": "window.extra = 'unshared';"}
    for path, text in original.items():
        (tmp_path / path).write_bytes(text.encode())
    sources, omitted = source_bundle(tmp_path, "index.html")
    assert sources == original and not omitted
    packed, metadata = share_embedded_source_files(sources)
    record, = metadata["references"]
    assert record["path"] == "game.js"
    assert record["byte_offset"] == len(prefix.encode()) > len(prefix)
    assert record["byte_length"] == len(code.encode())
    assert record["sha256"] == hashlib.sha256(code.encode()).hexdigest()
    assert restore_embedded_source_files(packed, metadata) == original
    judged, projections, lines = project_source_for_judge(sources)
    assert "game.js" not in judged and "game.js" not in lines["line_counts"]
    assert projections["embedded_file_aliases"] == metadata
    assert all((tmp_path / path).read_bytes() == text.encode() for path, text in original.items())


@pytest.mark.parametrize("defect", ["byte", "offset", "length", "hash", "cycle", "duplicate"])
def test_embedded_source_restore_rejects_tampering(defect):
    code = "const game = '原始';\n" * 100
    packed, metadata = share_embedded_source_files({"index.html": "<script>" + code + "</script>",
                                                   "game.js": code})
    record = metadata["references"][0]
    if defect == "byte":
        packed["index.html"] += "x"
    elif defect == "offset":
        record["byte_offset"] += 1
    elif defect == "length":
        record["byte_length"] -= 1
    elif defect == "hash":
        record["sha256"] = "0" * 64
    elif defect == "cycle":
        record["container"] = record["path"]
    else:
        metadata["references"].append(dict(record))
    with pytest.raises(ValueError):
        restore_embedded_source_files(packed, metadata)


def test_asset_omission_is_separate_and_cannot_masquerade_as_lossless_source_restore():
    import base64
    code = 'window.asset = "data:image/png;base64,' + base64.b64encode(b"x" * 4000).decode() + '";'
    original = {"index.html": "<script>" + code + "</script>", "assets.js": code}
    shared, aliases = share_embedded_source_files(original)
    assert restore_embedded_source_files(shared, aliases) == original
    projected, metadata = project_source_for_model(original)
    assert metadata["embedded_base64_payloads"]
    with pytest.raises(ValueError, match="original bytes"):
        restore_embedded_source_files(projected, metadata["embedded_file_aliases"])


def test_line_display_fallback_preserves_complete_source_and_original_line_identity():
    raw = {"game.js": "1|literal source prefix\r\nwindow.场景 = 1;\nfinal without newline"}
    sources, projections, lines = project_source_for_judge(raw)
    material = {"source_files": sources, "source_line_references": lines,
                "source_projections": projections, "source_file_sha256": {"game.js": "unchanged"}}
    before = deepcopy(material)
    fallback = remove_source_display_labels(material)
    assert fallback["source_files"] == raw and material == before
    assert fallback["source_line_references"]["line_counts"] == lines["line_counts"]
    assert fallback["source_file_sha256"] == material["source_file_sha256"]
    assert remove_source_display_labels(fallback) is fallback
    material["source_files"]["game.js"] += "\nnot a numbered source line"
    with pytest.raises(ValueError):
        remove_source_display_labels(material)


def test_shared_original_script_path_still_resolves_exact_visible_quote(tmp_path):
    from app.services.atomic_scene import _runtime_refs
    (tmp_path / "source").mkdir()
    code = "window.scene = 1;\n" * 100
    (tmp_path / "source/game.js").write_bytes(code.encode())
    (tmp_path / "source/index.html").write_text("<script>" + code + "</script>")
    (tmp_path / "request.json").write_text('{"entry":"index.html"}')
    sources, _ = source_bundle(tmp_path / "source", "index.html")
    projected, metadata = project_source_for_model(sources)
    assert "game.js" not in projected
    assert metadata["embedded_file_aliases"]["references"][0]["path"] == "game.js"
    ref = {"kind": "source", "path": "game.js", "sha256": hashlib.sha256(code.encode()).hexdigest(),
           "quote": "window.scene = 1;"}
    assert _runtime_refs([ref], {}, tmp_path) == [(ref, {"stage": "source", "source_quote": ref["quote"]})]


def test_verified_library_region_requires_exact_bytes_and_preserves_custom_runtime(monkeypatch):
    runtime = "window.__sequence = () => 0.5;\n"
    library = "\n/* compiled library */ var LIB = __sequence();\n"
    record = {"sha256": hashlib.sha256(library.encode()).hexdigest(), "bytes": len(library.encode()),
              "characters": len(library), "candidate_prefix": library[:15], "candidate_suffix": library[-10:],
              "reference": "independently-verified-fixture", "verification": "exact_independently_reproduced_library_transform",
              "package": "fixture@1", "build": {"define": {"Math.random": "__sequence"}},
              "inputs": [{"sha256": "0" * 64}], "notice": "Derived library, not raw upstream.",
              "visible_customizations": {"retained_runtime_source": runtime,
                                        "retained_runtime_source_sha256": hashlib.sha256(runtime.encode()).hexdigest()}}
    monkeypatch.setattr("app.services.scene_source.verified_vendor_manifest",
                        lambda: {"embedded_regions": [], "derived_regions": [record]})
    original = runtime + "<script>" + library + "</script>\nwindow.game = 1;"
    projected, records = project_verified_library_regions({"renamed.html": original})
    assert projected["renamed.html"].startswith(runtime + "<script>")
    assert projected["renamed.html"].endswith("</script>\nwindow.game = 1;")
    assert records[0]["visible_customizations"] == record["visible_customizations"]
    assert records[0]["build"] == record["build"] and records[0]["inputs"] == record["inputs"]
    for changed in [original.replace("var LIB", "var Lib"), original.replace("0.5", "0.7")]:
        projected, records = project_verified_library_regions({"renamed.html": changed})
        assert projected == {"renamed.html": changed} and not records


@pytest.mark.parametrize("text", [
    "const fs = require('fs'), path = require('path');",
    "/* build tool */\nconst {chromium} = require('playwright');\n(async()=>{await chromium.launch()})();",
    "#!/usr/bin/env node\n'use strict'; // real import follows\nimport fs from 'node:fs';",
    "import {readFile} from 'fs/promises';",
])
def test_unconditional_node_dependency_preamble_is_recognized(text):
    assert is_offline_node_tool(text)


@pytest.mark.parametrize("text", [
    "// const fs = require('fs');\nwindow.game = true;",
    "const example = \"require('node:fs')\";",
    "const template = `const fs = require('fs');`;",
    "/* import fs from 'node:fs'; */ window.game = true;",
    "if (typeof require !== 'undefined') { const fs = require('fs'); }",
    "(function(require) { const fs = require('fs'); })(browserLoader);",
    "const fs = browser ? null : require('fs');",
    "const fs = require('fs'); function require(name) { return window.modules[name]; }",
    "import {scene} from './game.js';",
])
def test_browser_compatibility_and_literal_snippets_remain_supplied(text):
    assert not is_offline_node_tool(text)


def test_node_tools_do_not_pull_alternate_html_but_browser_references_win(tmp_path):
    original = {"index.html": '<script src="game.js"></script>',
                "game.js": "window.scene = true;",
                "shot.js": "const {chromium} = require('playwright'); const url = 'viewer.html';",
                "viewer.html": "<html>offline viewer</html>"}
    for path, text in original.items():
        (tmp_path / path).write_text(text)
    sources, omitted = source_bundle(tmp_path, "index.html")
    assert set(sources) == {"index.html", "game.js"}
    assert omitted == {"shot.js": "node_build_tool", "viewer.html": "unreferenced_alternate_html"}
    (tmp_path / "game.js").write_text('load("shot.js");')
    sources, omitted = source_bundle(tmp_path, "index.html")
    assert set(sources) == set(original) and not omitted


def test_build_packs_request_before_provider_dispatch_without_mutating_disk(tmp_path, monkeypatch):
    material = request_material()
    material["request.json"]["entry"] = "index.html"
    (tmp_path / "source").mkdir()
    code = "window.scene = 1;\n" * 100
    (tmp_path / "source/index.html").write_text("<script>" + code + "</script>")
    (tmp_path / "source/game.js").write_text(code)
    request = tmp_path / "request.json"
    request.write_text(json.dumps(material["request.json"], ensure_ascii=False))
    before = request.read_bytes()
    captured = {}
    class StopBeforeProvider(Exception):
        pass
    def inspect(path, value):
        assert path.name == "build-1-request.json"
        prompt = value["prompt"]
        captured.update(json.loads(prompt[prompt.index('{"request.json":'):]))
        raise StopBeforeProvider
    monkeypatch.setattr("app.services.scene_harness.write_json", inspect)
    with pytest.raises(StopBeforeProvider):
        asyncio.run(invoke_json(tmp_path, "Build.", "build-1", "deepseek-api+offline", 60))
    assert restore_request_material(captured)["request.json"] == material["request.json"]
    assert "game.js" not in captured["source_files"]
    assert captured["source_file_sha256"]["game.js"] == hashlib.sha256(code.encode()).hexdigest()
    assert captured["source_inventory"]["files"]["game.js"]["source_text_shared_with"] == "index.html"
    assert request.read_bytes() == before


def test_judge_falls_back_to_complete_unlabelled_source_before_budget_rejection(tmp_path, monkeypatch):
    (tmp_path / "source").mkdir()
    text = "x\n" * 10_000
    (tmp_path / "source/index.html").write_text(text)
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html", "context": "x" * 900_000}))
    (tmp_path / "runtime.json").write_text('[{"id":"s","events":[]}]')
    captured = {}
    class StopBeforeProvider(Exception):
        pass
    def stop(path, value):
        assert path.name == "judgment-request.json"
        captured.update(json.loads(value["prompt"][value["prompt"].index('{"request.json":'):]))
        assert len(value["prompt"]) <= 950_000
        raise StopBeforeProvider
    monkeypatch.setattr("app.services.scene_harness.write_json", stop)
    with pytest.raises(StopBeforeProvider):
        asyncio.run(invoke_json(tmp_path, "Judge.", "judgment", "deepseek-api+offline", 60))
    assert captured["source_files"]["index.html"] == text
    assert captured["source_line_references"]["encoding"] == "original_lines_without_display_labels_v1"
