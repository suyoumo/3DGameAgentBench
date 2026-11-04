"""T155: verify saved close-hauled observations; do not score default motion as play."""
import json
import math
import pathlib
import sys

source = pathlib.Path(sys.argv[1])
data = json.loads(pathlib.Path(sys.argv[2]).read_text())
scene = data["scene"]
aliases = data.get("state_aliases", {})


def field(state, path):
    if path in aliases:
        return state.get(aliases[path])
    value = state
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def finite(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)


if not source.is_dir() or not scene.get("events"):
    raise ValueError("T155 source/evidence missing")
window_actions = {e["action_index"] for e in scene["events"] if "action_index" in e}
native_controls = []
control_keys = {"a", "d", "w", "s", "arrowleft", "arrowright", "arrowup", "arrowdown"}
for action in scene.get("actions", []):
    if action["action_index"] not in window_actions:
        continue
    for edge in action.get("input_edges", []):
        if edge.get("key", "").lower() in control_keys and edge.get("kind") in {"press", "key_down"}:
            native_controls.append(edge["key"])
states = [e["state"] for e in scene["events"] + scene.get("samples", [])]
observations = []
for state in states:
    if field(state, "phase") != "sailing":
        continue
    values = [field(state, p) for p in
              ["boat.velocity.x", "boat.velocity.z", "wind.vector.x", "wind.vector.z"]]
    if not all(finite(x) for x in values):
        continue
    vx, vz, wx, wz = values
    wind = math.hypot(wx, wz)
    if wind <= 0:
        continue
    observations.append({"upwind_speed": -(vx*wx+vz*wz)/wind,
                         "wind_angle": field(state, "wind.trueWindAngleDeg"),
                         "input": field(state, "input")})
if not observations:
    observed = {"name": "t155.upwind_observations", "status": "UNKNOWN",
                "reason": "No usable original sailing velocity/local wind observations"}
else:
    observed = {"name": "t155.upwind_observations",
                "status": "PASS" if any(o["upwind_speed"] > 0 for o in observations) else "UNKNOWN",
                "detail": {"observations": len(observations),
                           "max_upwind_speed": max(o["upwind_speed"] for o in observations)}}
trigger = {"name": "t155.native_trigger", "status": "PASS" if native_controls else "UNKNOWN",
           "detail": {"native_controls_in_selected_window": native_controls},
           "reason": "" if native_controls else
           "Only start/wait within the selected window; later steering cannot be imported into it"}
print(json.dumps({"schema": "functional-checks/v1", "checks": [observed, trigger],
                  "notice": "Observed upwind motion and fulfilled native trigger are separate checks; "
                            "one window does not establish full tack/momentum regression"},
                 ensure_ascii=False, indent=2))
