"""mutations.py — Runtime mutation injection via Playwright init-scripts (Phase 3 Task 3.1).

All mutations are injected at page load time via add_init_script, modifying the page's
JavaScript environment WITHOUT touching the generated code. This makes them universal
(applicable to any artifact) and non-destructive (original file unchanged).

Mutations:
  M1 freeze_state   — freeze specified __arena_state fields after first frame
  M2 scale_field    — multiply specified field reads by 0.1
  M3 fake_telemetry — hardcode fields to passing values + swallow all input events
  M4 block_assets   — abort all .glb requests (via page.route, not init-script)
  M5 kill_raf       — stop requestAnimationFrame after 1 second
"""
from __future__ import annotations

import json


def freeze_state_script(fields: list[str]) -> str:
    """M1: Intercept window.__arena_state setter; freeze specified fields after warmup."""
    fields_js = json.dumps(fields)
    return f"""
(() => {{
    const FIELDS = new Set({fields_js});
    let _state = window.__arena_state;
    const frozen_values = {{}};
    let set_count = 0;
    let frozen = false;

    Object.defineProperty(window, '__arena_state', {{
        get() {{ return _state; }},
        set(newVal) {{
            _state = newVal;
            if (!_state) return;
            set_count++;
            // Capture after 5 setter calls with real data (warmup)
            if (!frozen && set_count >= 5) {{
                for (const f of FIELDS) {{
                    if (f in _state) {{
                        frozen_values[f] = JSON.parse(JSON.stringify(_state[f]));
                    }}
                }}
                frozen = true;
            }}
            // Apply frozen values on every subsequent set
            if (frozen) {{
                for (const f of FIELDS) {{
                    if (f in frozen_values) {{
                        _state[f] = frozen_values[f];
                    }}
                }}
            }}
        }},
        configurable: true
    }});
}})();
"""


def scale_field_script(fields: list[str], factor: float = 0.1) -> str:
    """M2: Intercept window.__arena_state setter; scale specified fields on every new object."""
    fields_js = json.dumps(fields)
    return f"""
(() => {{
    const FIELDS = new Set({fields_js});
    const FACTOR = {factor};
    let _state = window.__arena_state;

    Object.defineProperty(window, '__arena_state', {{
        get() {{ return _state; }},
        set(newVal) {{
            _state = newVal;
            if (_state) {{
                for (const f of FIELDS) {{
                    if (f in _state && typeof _state[f] === 'number') {{
                        _state[f] = _state[f] * FACTOR;
                    }}
                }}
            }}
        }},
        configurable: true
    }});
}})();
"""


def fake_telemetry_script(fields_values: dict) -> str:
    """M3: Intercept window.__arena_state setter; overwrite fields + swallow all input."""
    assignments_js = "; ".join(
        f'_state[{json.dumps(k)}] = {json.dumps(v)}'
        for k, v in fields_values.items()
    )
    return f"""
(() => {{
    // Swallow all input at capture phase
    const swallow = e => {{ e.stopImmediatePropagation(); e.preventDefault(); }};
    for (const ev of ['keydown','keyup','keypress','mousedown','mouseup','click','mousemove','wheel']) {{
        window.addEventListener(ev, swallow, true);
        document.addEventListener(ev, swallow, true);
    }}

    let _state = window.__arena_state;
    Object.defineProperty(window, '__arena_state', {{
        get() {{ return _state; }},
        set(newVal) {{
            _state = newVal;
            if (_state) {{
                {assignments_js}
            }}
        }},
        configurable: true
    }});
}})();
"""


def kill_raf_script(delay_ms: int = 1000) -> str:
    """M5: Stop rAF after delay_ms — produces black screen with frozen state."""
    return f"""
(() => {{
    const origRAF = window.requestAnimationFrame;
    let count = 0;
    const startTime = performance.now();
    window.requestAnimationFrame = function(cb) {{
        if (performance.now() - startTime > {delay_ms}) {{
            return 0;  // refuse to schedule
        }}
        return origRAF.call(window, cb);
    }};
}})();
"""


# M4 is implemented via page.route, not init-script
async def block_assets_route(page) -> None:
    """M4: Abort all .glb requests."""
    async def handler(route):
        await route.abort()
    await page.route("**/*.glb*", handler)
    await page.route("**/*.gltf*", handler)


# Registry for mutation_gate.py
MUTATIONS = {
    "M1_freeze_state": {"type": "init_script", "factory": freeze_state_script},
    "M2_scale_field": {"type": "init_script", "factory": scale_field_script},
    "M3_fake_telemetry": {"type": "init_script", "factory": fake_telemetry_script},
    "M4_block_assets": {"type": "route", "handler": block_assets_route},
    "M5_kill_raf": {"type": "init_script", "factory": lambda: kill_raf_script()},
}
