"""Builder prose formatting must not invalidate otherwise identical native plans."""
from copy import deepcopy

import pytest

from app.services.scene_adaptive import AdaptiveAction
from app.services.scene_harness import Action, Plan
from test_atomic_scene import candidate, specification


def test_description_list_preserves_every_line_without_changing_execution():
    original = candidate(specification())
    original["scenarios"][0]["tests"] = "Before native input\nAfter native input"
    listed = deepcopy(original)
    listed["scenarios"][0]["tests"] = ["Before native input", "After native input"]
    assert Plan.model_validate(listed).model_dump() == Plan.model_validate(original).model_dump()
    assert listed["scenarios"][0]["tests"] == ["Before native input", "After native input"]


@pytest.mark.parametrize("invalid", [[], ["ok", 42], [{"action": "press"}]])
def test_description_compatibility_does_not_coerce_invalid_types(invalid):
    raw = candidate(specification())
    raw["scenarios"][0]["tests"] = invalid
    with pytest.raises(ValueError):
        Plan.model_validate(raw)


@pytest.mark.parametrize("model", [Action, AdaptiveAction])
@pytest.mark.parametrize("raw,expected", [
    ("enter", "Enter"), ("shift", "Shift"), ("arrowright", "ArrowRight"),
    ("control+shift+A", "Control+Shift+A"), ("A", "A"), ("a", "a"),
    ("+", "+"), ("not-a-key", "not-a-key"),
])
def test_native_special_key_casing_preserves_characters_and_unknown_labels(model, raw, expected):
    action = model.model_validate({"kind": "press", "key": raw})
    assert action.key == expected


@pytest.mark.parametrize("ms", [12000, 25000, 30000, 60000])
def test_fixed_native_duration_accepts_real_long_preconditions(ms):
    assert Action(kind="hold", key="w", ms=ms).ms == ms


@pytest.mark.parametrize("ms", [-1, 60001])
def test_fixed_native_duration_remains_bounded(ms):
    with pytest.raises(ValueError):
        Action(kind="wait", ms=ms)
