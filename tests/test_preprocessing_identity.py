"""Preprocessing policy data must travel with, and invalidate, evaluator identities."""
import shutil

import pytest

from app.services import evidence_contract, scene_harness

VENDOR = "authoring_module/arena_authoring/vendor/three/build/"


def _snapshot(destination):
    for name in evidence_contract.EVALUATOR_FILES:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(evidence_contract.REPOSITORY / name, target)
    return destination


@pytest.mark.parametrize("filename", ["three.core.min.js", "three.module.min.js"])
def test_changed_vendor_exclusion_policy_invalidates_identity(tmp_path, monkeypatch, filename):
    root = _snapshot(tmp_path / "evaluator")
    reference = root / VENDOR / filename
    reference.parent.mkdir(parents=True, exist_ok=True)
    reference.write_text("const libraryFixture = 1;\n")
    game = tmp_path / "game"
    game.mkdir()
    (game / "index.html").write_text('<script src="renamed.js"></script>')
    (game / "renamed.js").write_bytes(reference.read_bytes())
    monkeypatch.setattr(evidence_contract, "REPOSITORY", root)
    monkeypatch.setattr(scene_harness, "__file__", str(root / "app/services/scene_harness.py"))
    before_sources, before_omitted = scene_harness.source_bundle(game, "index.html")
    before_identity = evidence_contract.evaluator_fingerprint()[1]
    assert "renamed.js" not in before_sources
    assert before_omitted["renamed.js"] == "engine_library"

    # Only the evaluator's exclusion reference changes; the evaluated game does not.
    reference.write_text("const differentLibraryFixture = 2;\n")
    after_sources, after_omitted = scene_harness.source_bundle(game, "index.html")
    assert after_sources["renamed.js"] == "const libraryFixture = 1;\n"
    assert "renamed.js" not in after_omitted
    assert evidence_contract.evaluator_fingerprint()[1] != before_identity


def test_changed_syntax_checker_invalidates_identity(tmp_path, monkeypatch):
    root = _snapshot(tmp_path / "evaluator")
    syntax = root / "app/services/scene_syntax.py"
    syntax.parent.mkdir(parents=True, exist_ok=True)
    syntax.write_text("def check_inserted_javascript(*args): return {'status': 'checked'}\n")
    monkeypatch.setattr(evidence_contract, "REPOSITORY", root)
    before = evidence_contract.evaluator_fingerprint()[1]
    syntax.write_text("def check_inserted_javascript(*args): raise ValueError('invalid')\n")
    assert evidence_contract.evaluator_fingerprint()[1] != before


@pytest.mark.parametrize("module", [
    "scene_payload.py", "frame_state_observer.py", "scene_advisory.py",
])
def test_changed_scene_evidence_processing_invalidates_identity(tmp_path, monkeypatch, module):
    root = _snapshot(tmp_path / "evaluator")
    relative = f"app/services/{module}"
    target = root / relative
    shutil.copy2(evidence_contract.REPOSITORY / relative, target)
    monkeypatch.setattr(evidence_contract, "REPOSITORY", root)
    before = evidence_contract.evaluator_fingerprint()[1]
    target.write_bytes(target.read_bytes() + b"\n# Changed evidence processing implementation.\n")
    assert evidence_contract.evaluator_fingerprint()[1] != before


def test_fingerprint_snapshot_preserves_source_omissions(tmp_path, monkeypatch):
    game = tmp_path / "game"
    game.mkdir()
    (game / "index.html").write_text('<script src="renamed.js"></script>')
    reference = evidence_contract.REPOSITORY / VENDOR / "three.core.min.js"
    (game / "renamed.js").write_bytes(reference.read_bytes())
    original_bundle = scene_harness.source_bundle(game, "index.html")
    original_inventory = scene_harness.source_inventory(game, *original_bundle)
    original_identity = evidence_contract.evaluator_fingerprint()
    root = _snapshot(tmp_path / "evaluator")
    monkeypatch.setattr(scene_harness, "__file__", str(root / "app/services/scene_harness.py"))
    monkeypatch.setattr(evidence_contract, "REPOSITORY", root)
    restored_bundle = scene_harness.source_bundle(game, "index.html")
    assert restored_bundle == original_bundle
    assert scene_harness.source_inventory(game, *restored_bundle) == original_inventory
    assert evidence_contract.evaluator_fingerprint() == original_identity
