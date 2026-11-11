"""Native pointer inputs must not claim ignored relative movement."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.scene_harness import Action, Plan, execute_plan, perform_action


@pytest.mark.parametrize("delta", [{"dx": 120}, {"dy": -80}, {"dx": 1, "dy": 1}])
def test_move_rejects_relative_deltas_instead_of_logging_ignored_motion(delta):
    with pytest.raises(ValueError, match="absolute x/y"):
        Action(kind="move", **delta)


def test_native_move_uses_absolute_coordinates_and_wheel_keeps_its_deltas():
    page = SimpleNamespace(mouse=SimpleNamespace(move=AsyncMock(), wheel=AsyncMock()))
    asyncio.run(perform_action(page, Action(kind="move", x=87, y=143)))
    page.mouse.move.assert_awaited_once_with(87, 143)
    asyncio.run(perform_action(page, Action(kind="wheel", dx=12, dy=-23)))
    page.mouse.wheel.assert_awaited_once_with(12, -23)


def test_absolute_move_has_actual_native_pointer_observations(tmp_path):
    (tmp_path / "index.html").write_text("""<!doctype html><link rel="icon" href="data:,">
<script>window.__arena_state={points:[]};
addEventListener('mousemove', e => window.__arena_state.points.push([e.clientX,e.clientY]));
</script>""")
    plan = Plan.model_validate({"summary": "Observe native absolute pointer motion", "scenarios": [{
        "id": "pointer", "criterion_id": "C1", "goal": "Move to distinct coordinates",
        "tests": "Read actual mousemove events", "forbidden": ["synthetic events"],
        "source_evidence": ["index.html mousemove listener"], "boot_js": "!!window.__arena_state",
        "actions": [{"kind": "move", "x": 40, "y": 50}, {"kind": "move", "x": 140, "y": 180}],
    }]})
    row, = asyncio.run(execute_plan(tmp_path, "index.html", plan, tmp_path, record_video=False))
    assert row["events"][-2]["state"]["points"][-1] == [40, 50]
    assert row["events"][-1]["state"]["points"][-1] == [140, 180]
    assert all(a["action"]["dx"] == a["action"]["dy"] == 0 for a in row["actions"])
