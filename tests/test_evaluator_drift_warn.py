import pytest

from app.services import trajectory_evaluator as te


def _drifted(monkeypatch):
    monkeypatch.setattr(te, "evaluator_sha256", lambda: "changed-on-disk")


def test_strict_mode_still_refuses_drift(monkeypatch):
    monkeypatch.delenv("ARENA_EVALUATOR_DRIFT", raising=False)
    _drifted(monkeypatch)
    with pytest.raises(te.EvaluatorMismatch, match="changed since startup"):
        te.require_loaded_evaluator(te.LOADED_EVALUATOR_SHA256)


def test_warn_mode_continues_on_file_drift(monkeypatch, caplog):
    monkeypatch.setenv("ARENA_EVALUATOR_DRIFT", "warn")
    _drifted(monkeypatch)
    monkeypatch.setattr(te, "find_spec", lambda name: None)  # isolate from local package layout
    monkeypatch.setattr(te, "LOCAL_PACKAGES", {})
    with caplog.at_level("WARNING"):
        assert te.require_loaded_evaluator(te.LOADED_EVALUATOR_SHA256) == te.LOADED_EVALUATOR_SHA256
    assert "evaluator drift" in caplog.text


def test_warn_mode_continues_on_pinned_mismatch(monkeypatch, caplog):
    monkeypatch.setenv("ARENA_EVALUATOR_DRIFT", "warn")
    monkeypatch.setattr(te, "LOCAL_PACKAGES", {})
    with caplog.at_level("WARNING"):
        assert te.require_loaded_evaluator("old-pinned-spec") == te.LOADED_EVALUATOR_SHA256
    assert "Evaluator code mismatch" in caplog.text
