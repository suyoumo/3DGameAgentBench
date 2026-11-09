import asyncio
import json

from scripts.native_visual_judge import capture, scope_evidence_for_atom


def test_native_http_supports_modules_and_records_ordered_timestamped_inputs(tmp_path):
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text('<script type="module" src="./game.js"></script><h1>Test</h1>')
    (source / "game.js").write_text('''
        window.__arena_state = {presses: 0};
        document.addEventListener('keydown', e => {
            if (e.key === 'q') window.__arena_state.presses++;
        });
        console.log('module loaded');
    ''')
    original = {p.name: p.read_bytes() for p in source.iterdir()}
    output = tmp_path / "capture"
    config = {"source": str(source), "output": str(output), "task": "fixture", "checkpoint": 1,
              "model": "fixture", "reset": False,
              "actions": [{"kind": "press", "key": "q"}, {"kind": "wait", "ms": 20},
                          {"kind": "press", "key": "q"}]}
    evidence = asyncio.run(capture(config))
    assert evidence["navigation_scheme"] == "http"
    assert not evidence["page_errors"]
    assert evidence["snapshots"][0]["state"] == {"presses": 0}
    assert evidence["snapshots"][-1]["state"] == {"presses": 2}
    assert [row.get("key") for row in evidence["inputs"] if row["kind"] == "press"] == ["Enter", "q", "q"]
    assert any(row["text"] == "module loaded" for row in evidence["console"])
    for row in evidence["snapshots"]:
        assert row["state_start_ms"] <= row["state_end_ms"] <= row["image_start_ms"] <= row["image_end_ms"]
        assert row["image_start_ms"] >= evidence["inputs"][row["after_input_index"]]["end_ms"]
    assert evidence["capture_capabilities"]["continuous_visual"] is False
    assert json.loads((output / "evidence.json").read_text()) == evidence
    assert original == {p.name: p.read_bytes() for p in source.iterdir()}


def test_frozen_action_plan_executes_exactly_and_scope_uses_explicit_indices(tmp_path):
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text('<script>window.__arena_state={};</script><h1>Ready</h1>')
    metadata = {"action_plan_atom_coverage": [{"atom_id": "q", "covered_action_indices": [1]}]}
    config = {"source": str(source), "output": str(tmp_path / "capture"), "task": "fixture",
              "checkpoint": 1, "model": "fixture", "action_plan_metadata": metadata,
              "actions": [{"kind": "press", "key": "r"}, {"kind": "press", "key": "q"},
                          {"kind": "press", "key": "q"}]}
    evidence = asyncio.run(capture(config))
    assert [row.get("key") for row in evidence["inputs"] if row["kind"] == "press"] == ["r", "q", "q"]
    assert [row.get("action_plan_index") for row in evidence["snapshots"]] == [None, 0, 1, 2]
    scoped, _ = scope_evidence_for_atom("q", evidence, metadata, enabled=True)
    assert [row["label"] for row in scoped["snapshots"]] == ["file-title", "action-01", "action-02"]


def test_native_wheel_reaches_the_selected_surface_and_records_actual_input(tmp_path):
    source = tmp_path / "game"
    source.mkdir()
    html = """<style>body{margin:0}#surface{width:100vw;height:100vh}</style>
      <div id="surface">View</div><script>
      window.__arena_state={wheel:[]};
      document.getElementById('surface').addEventListener('wheel', event => {
        event.preventDefault();
        window.__arena_state.wheel.push({x:event.clientX,y:event.clientY,
          dx:event.deltaX,dy:event.deltaY,trusted:event.isTrusted});
      }, {passive:false});
      </script>"""
    (source / "index.html").write_text(html)
    action = {"kind": "wheel", "x": 320, "y": 240,
              "delta_x": 5, "delta_y": -120, "settle_ms": 100}
    evidence = asyncio.run(capture({
        "source": str(source), "output": str(tmp_path / "capture"),
        "task": "fixture", "checkpoint": 1, "model": "fixture",
        "action_plan_metadata": {}, "actions": [action],
    }))
    assert not evidence["page_errors"]
    assert evidence["snapshots"][0]["state"]["wheel"] == []
    assert evidence["snapshots"][1]["state"]["wheel"] == [
        {"x": 320, "y": 240, "dx": 5, "dy": -120, "trusted": True}]
    assert len(evidence["inputs"]) == 2
    record = evidence["inputs"][1]
    assert all(record[k] == v for k, v in action.items())
    assert record["start_ms"] <= record["end_ms"] <= record["settled_ms"]
    assert evidence["snapshots"][1]["after_input_index"] == 1
    assert (source / "index.html").read_text() == html
