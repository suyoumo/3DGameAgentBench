"""Preparation may precede the game's next publication of its exported state."""
import asyncio
import json

import pytest

from app.services.scene_harness import InvalidAttempt, Plan, execute_plan, validate_captured_runtime


@pytest.mark.parametrize("published_value", [True, 1, False])
def test_preparation_waits_for_publication_but_requires_boolean_ready(tmp_path, published_value):
    game, work = tmp_path / "game", tmp_path / "work"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text("""<script>
      window.native = {prepared:false, inputs:0};
      window.__arena_state = {ready:false};
      addEventListener('keydown', () => { native.inputs++; });
    </script>""")
    value = json.dumps(published_value)
    plan = Plan.model_validate({"summary": "Wait for original asynchronous state publication",
        "scenarios": [{"id": "setup", "criterion_id": "C1",
            "goal": "Act after published preparation", "tests": "Check native exported state",
            "forbidden": ["treat preparation failure as game failure"],
            "source_evidence": ["index.html"],
            "prepare_js": "(() => { native.prepared=true; setTimeout(() => { "
                          f"window.__arena_state.ready={value};"
                          "}, 150); return true; })()",
            "ready_js": "window.__arena_state.ready",
            "observe_js": "({prepared:native.prepared, inputs:native.inputs, ready:__arena_state.ready})",
            "actions": [{"kind": "press", "key": "Enter"}]}]})
    if published_value is True:
        runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
        validate_captured_runtime(plan, runtime, work, record_video=False)
        row, = runtime
        assert row["events"][-1]["state"] == {"prepared": True, "inputs": 1, "ready": True}
        assert row["preparation"]["readiness"]["initial_result"] is False
        assert row["preparation"]["readiness"]["checks"] >= 2
    else:
        with pytest.raises(InvalidAttempt, match="prepared state failed validation"):
            asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
        row, = json.loads((work / "runtime.json").read_text())
        assert row["actions"] == []
        assert row["events"][-1]["state"]["inputs"] == 0
        assert row["preparation"]["validated"] is False
