import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Callable, Awaitable

from app.config import HarnessSpec, browser_launch_args, get_harness_spec, settings
from app.schemas import CHECK_TYPE_ALIASES
from app.services.scoring import (
    EVIDENCE_NOT_EVALUATED,
    JudgeUnmeasurable,
    detect_infra_failure,
)
from app.services.visual_floor import VISUAL_STATS_JS, asset_kind, classify

log = logging.getLogger(__name__)

BROWSER_TOOL_SRC = Path(__file__).parent / "browser_tool.py"

JUDGE_PROMPT = """You are an expert game QA judge. Verify whether each criterion is met by examining pre-collected evidence and optionally playing the game.

## Pre-Collected Evidence (USE THESE FIRST — they already include dynamic test results)

- `scene_info.json` — **PRIMARY EVIDENCE**. Contains:
  - `game_type`: "3d_threejs", "2d_canvas" or "dom"
  - `three_version`: THREE.REVISION actually loaded (null if Three.js not present)
  - `console_errors`: JS errors/warnings from page load (e.g. asset load failures)
  - `dom_diag`: **errors the page swallowed into its own UI instead of throwing**
    - `error_lines`: error-looking text found in the rendered DOM
    - `blocking_overlay`: {{text, coverage_pct}} — an element covering most of the viewport (a stuck
      loading screen or error panel). If this is non-null the app never reached a playable state,
      **even when `console_errors` is empty** — apps that catch their own exceptions produce no page error.
  - `asset_requests`: map of each .glb URL → {{status, ok}} (which assets actually loaded over the network)
  - `assets_loaded` / `assets_failed`: counts of .glb that loaded vs failed
  - `loader_diag`: {{has_three, has_gltf_loader, has_draco_loader, mentions_draco, sets_decoder_path, uses_promise_all, inline_chars}}
    — `sets_decoder_path=false` while GLB assets are Draco-compressed is the #1 cause of "assets not loading"
    — `uses_promise_all=true` + "Cannot read properties of undefined (reading 'scene')" error = Promise.all result accessed by named key (array vs object bug)
  - `input.keyboard`: {{keys_pressed, caused_change, state_diff, window_ms, pixels_changed}} — result of
    the automated keyboard test
  - `input.mouse`: {{ops, caused_change, state_diff, pointer_lock_acquired, window_ms, pixels_changed}} —
    result of the automated mouse test (click / drag / hover / wheel / right-click on the canvas)
  - `input.self_advancing`: {{keys, diff, pixels_changed}} — state keys and pixels that moved during an
    idle window with NO input. These are subtracted from the two `state_diff`s above, so a frame counter
    or clock cannot masquerade as a response to input. `state_diff_unattributed` holds the raw
    pre-subtraction diff if you want to see what was discounted.
    **If `self_advancing.pixels_changed` is true, `pixels_changed` on the input channels proves nothing** —
    the scene animates on its own. Only trust pixel evidence for input when the idle window was static.
  - `keyboard_caused_change` / `mouse_caused_change`: booleans, **evaluate them separately** (see rules)
  - `exposes_no_state`: true means the app never set `window.__arena_state`. Both input booleans are then
    false for lack of a probe, NOT because input is broken — fall back to pixels and code inspection.
  - `liveness`: {{frames_delta, fps_estimate, draw_calls_delta, drawing, state_advancing,
    pixels_changed_between_frames, pixel_change_pct, verdict, fps_measurable, fps_is_host_limited}}
    — measured over a ~1.5 s idle window. `frames_delta` counts real requestAnimationFrame ticks;
    `draw_calls_delta` counts draw calls (WebGL draw* and Canvas 2D rasterization calls, so it is
    positive for both 3D and pure-2D apps); `pixels_changed_between_frames` compares two
    screenshots taken 1.5 s apart.
  - `host_gl`: {{renderer, vendor, software}} — which GL implementation the browser got.
    **If `liveness.fps_measurable` is false, `fps_estimate` is a property of the judge machine and
    not of the app.** Software WebGL holds any non-trivial 3D scene under 10 FPS no matter how the
    code is written, and it also slows the page enough that scripted input takes seconds to land.
  - `audio_probe`: {{context_created, context_state, nodes_started, node_types}} — Web Audio actually
    instantiated and started at runtime (this is the ONLY audio evidence available; there is no recording)
  - `game_loop_running`: true/false — is the game loop ticking?
  - `meshes`: list of 3D objects in scene (type, color, position)
  - `state_before_input` / `state_after_input` / `state_diff`: combined snapshot of the input tests
  - `state`: `window.__arena_state` as it was **on load, before any input was sent** — use it for
    initial-condition criteria only. `state_final` is the same object after every probe finished.
    For "did X change", read the diffs, never these two snapshots.
  - `html_info.inline_script_chars`: approximate code size
- `screenshots/` — PNG screenshots: initial, after_keyboard, after_mouse, after_2s (READ these images)
- `index.html` — The game's source code
- `criteria.json` — The list of criteria to evaluate. **Each criterion carries `check_type` and
  `verification_hint` — use them**: `verification_hint` tells you the concrete steps that prove or
  disprove the criterion, and `check_type` tells you which evidence channel is authoritative.
  Every criterion also carries `input_modality` (`keyboard` / `mouse` / `both` / `unspecified`),
  derived from the criterion's own wording. It tells you which input to drive to test the criterion:
  read `input.keyboard` / `input.mouse` accordingly, and if you have to reproduce the behaviour
  yourself with `./bt`, use that modality's commands. `unspecified` means the wording names no
  input — work the controls out from the code or the prompt, and do not assume keyboard.

## Which evidence channel is authoritative, by `check_type`

| check_type | Judge from |
|---|---|
| `visual` | screenshots + `meshes` / `scene_children` + `liveness.drawing` |
| `scene_graph` | `scene_children`, `meshes`, `lights` |
| `state_change` | `state_diff`, `liveness.state_advancing` |
| `interaction`, `input_response` | `input.keyboard` for key-driven behaviour, `input.mouse` for click/drag/aim-driven behaviour — follow the criterion's `input_modality` |
| `physics` | `liveness` (frames/pixels) + `state_diff` over time + screenshots |
| `ai_behavior` | state fields changing over the idle window + screenshots |
| `audio` | `audio_probe` (+ code inspection of the Web Audio graph) |
| `console_error` | `console_errors` + `dom_diag.error_lines` — PASS means the page is clean, so an empty list is a PASS, not missing evidence |
| `performance` | `liveness.fps_estimate`, `frames_delta`, `draw_calls_delta` — **only if `liveness.fps_measurable` is true**; otherwise see the performance rule below |

## Efficient Workflow (EVIDENCE-FIRST — do NOT read the whole code file)

1. Read `scene_info.json` carefully — for MOST criteria this is sufficient (it captures asset loading, keyboard AND mouse input response, render liveness, DOM-level errors, audio, console errors, state, meshes).
2. Read `criteria.json` to know what to check, including each criterion's `check_type` and `verification_hint`.
3. Glance at `screenshots/` images for visual confirmation.
4. Decide PASS/FAIL for EACH criterion primarily from `scene_info.json`, using the channel its `check_type` maps to.
   - Only if a criterion genuinely requires code inspection, read a SMALL targeted section of `index.html` (grep for a specific function/keyword). DO NOT read the entire file — it may be thousands of lines and will exhaust your context.
   - Code inspection alone cannot PASS a runtime criterion (see Rules). If the automated evidence does not cover it, use `./bt` to test it yourself.
5. Keep each `reasoning` field CONCISE (1-2 sentences citing the key evidence).
6. Use `./bt` whenever the pre-collected evidence leaves a runtime criterion unresolved.

## CRITICAL: You MUST write `verdict.json` as your FINAL action
Do not stop until you have written `verdict.json`. Evaluate every criterion even if evidence is thin (mark FAIL with low confidence if unsure). A complete verdict with best-effort judgments is far better than no verdict.

## Dynamic Browser Control (optional — browser server is ALREADY RUNNING)

```bash
./bt state                    # Get window.__arena_state
./bt hold KeyW 2              # Hold W for 2 seconds
./bt press Enter              # Press a single key
./bt click                    # Left-click the centre of the largest canvas
./bt click 640 360 right      # Right-click at coordinates
./bt move 700 300             # Move/hover the mouse (mouse-look)
./bt drag 500 300 800 400     # Press → move → release (drag/aim/sculpt)
./bt wheel 0 -300             # Scroll wheel (zoom)
./bt screenshot test.png      # Take screenshot
./bt eval "expression"        # Run JS in page
./bt info                     # Page info + console errors + pointer lock + THREE.REVISION
./bt wait_until "expr" 10     # Wait until JS expr is truthy (10s timeout)
```

Use these when a criterion needs an interaction the automated pass did not cover (a specific
key, a click on a particular UI element, a menu that must be dismissed first). This is how you
turn "cannot tell from the evidence" into a real verdict instead of guessing from the code.

## Output — Write `verdict.json` as your LAST action

```json
[
  {{
    "criterion_id": "the_id_from_criteria",
    "passed": true,
    "confidence": 0.95,
    "failure_category": "none",
    "reasoning": "Cite specific evidence: console errors, state values, screenshot observations, code lines"
  }}
]
```

Confidence: 0.9-1.0 = clear evidence, 0.7-0.9 = strong, 0.5-0.7 = partial, <0.5 = weak.

`failure_category` (for FAILED criteria only — classifies the model weakness; use "none" if passed):
- "instruction_following" — model ignored an explicit requirement in the prompt (e.g. told to configure DRACOLoader but didn't; told to expose __arena_state but didn't)
- "asset_loading" — a required GLB/asset failed to load (check asset_requests / assets_failed)
- "api_misuse" — used a library API incorrectly (e.g. Promise.all result accessed by named key, wrong GLTFLoader usage)
- "logic_bug" — code logic is wrong (wrong math, broken state machine, off-by-one)
- "runtime_crash" — code throws an uncaught exception that halts execution (check console_errors / pageerror)
- "incomplete" — feature simply not implemented or stubbed out
- "performance" — implemented but too slow / hangs / times out

## Rules
- Evaluate ALL criteria in criteria.json
- Follow each criterion's `verification_hint`; judge from the channel its `check_type` maps to (table above)
- ROOT-CAUSE each failure: use `loader_diag`, `asset_requests`, `console_errors` and `dom_diag` to attribute the precise cause, then set `failure_category` accordingly
- If `assets_failed > 0` or `loader_diag.sets_decoder_path=false` with Draco assets → asset-dependent criteria FAIL with category "asset_loading" or "instruction_following"
- If `console_errors` show "Cannot read properties of undefined (reading 'scene')" with `uses_promise_all=true` → category "api_misuse"
- If `dom_diag.blocking_overlay` is non-null, or `dom_diag.error_lines` show an initialisation error → the app never became playable: FAIL the affected criteria with "runtime_crash", **even if `console_errors` is empty**. Confirm it in `screenshots/*_initial.png` first — a transparent HUD is reported under `overlay_candidates`, not `blocking_overlay`, but verify before failing a whole run on it.
- **Input criteria: check the matching channel, not the other one.**
  - key-driven behaviour (WASD movement, jump, hotkeys) → judge on `input.keyboard`; `keyboard_caused_change=false` with a key-driven criterion → FAIL
  - click / drag / aim / hover / raycast behaviour → judge on `input.mouse`; `mouse_caused_change=false` with a mouse-driven criterion → FAIL
  - Never FAIL a mouse-driven criterion because the keyboard test showed nothing, or vice versa
  - The two booleans are already corrected for self-advancing state (`input.self_advancing`), so
    `caused_change=true` means input genuinely moved something. But `caused_change=false` is only
    decisive when the app exposes state: if `exposes_no_state=true`, or the only relevant behaviour is
    visual and not reflected in `__arena_state`, that boolean carries no information — use
    `input.*.pixels_changed` (valid only if `self_advancing.pixels_changed=false`), or drive `./bt`
    yourself, before failing the criterion. Say which you did.
  - The mouse pass clicks the centre of the largest canvas (`mouse_target`). A control that lives in a
    DOM button outside the canvas may not have been hit at all — that is missing coverage, not a failure.
- `liveness.frames_delta=0` → nothing is animating: FAIL animation/physics criteria ("runtime_crash" if errors present, else "incomplete")
- `liveness.drawing=false` on a 3D app → the renderer never issued a draw call: the scene is not being rendered
- **Frame-rate criteria: only judge them if `liveness.fps_measurable` is true.** When it is false the
  host is rendering in software and a low `fps_estimate` is the machine's fault, not the app's. In that
  case do not FAIL a "runs at 60 FPS / smooth / no stutter" criterion on the number: judge whether the
  code does anything that is unconditionally expensive (per-frame allocation, geometry rebuilt every
  frame, no instancing for thousands of objects) and if it does not, PASS with `confidence <= 0.6` and
  say in `reasoning` that frame rate was not measurable on this host. A low FPS with
  `fps_measurable=true` is real evidence and should be judged as such.
- `audio` criteria: `audio_probe.nodes_started=0` means no sound was ever produced at runtime → FAIL. Code that merely constructs an AudioContext is not enough.
- Be FAIR: note if code logic is correct but runtime fails; still FAIL the runtime criterion
- Be STRICT: no evidence of working feature = FAIL
- **Code reading is not runtime evidence.** For `interaction`, `input_response`, `state_change`, `physics`,
  `ai_behavior` and `audio` criteria you may only PASS if a runtime channel confirms it
  (state_diff, input.*, liveness, audio_probe, or your own `./bt` test). If the code looks correct but no
  runtime channel confirms it, either run `./bt` to test it yourself, or FAIL it with `confidence <= 0.5`
  and say explicitly in `reasoning` that runtime confirmation was unavailable. Do not write
  "not directly tested but the code logic is complete" and PASS.
- Cite specific evidence in every reasoning field

> Screenshots are the ONLY visual channel and the automated input pass is the ONLY interaction
> channel unless you drive `./bt` yourself. If neither covers a criterion, say so — do not
> substitute a code reading for a runtime observation.

## EVIDENCE BRIEF (already extracted for you — use this, do NOT read scene_info.json)

The following JSON brief contains the key evidence signals (game type, input/liveness/dom/audio
channels, asset loading, console errors, and the state before/after the automated input pass plus
the diff). It is sufficient to judge MOST criteria — you do NOT need to open scene_info.json (it is
large and will waste your context). You may glance at `screenshots/` for visual confirmation. Judge
from this brief and write verdict.json promptly.

```json
<<EVIDENCE_BRIEF>>
```

## Original User Prompt
{prompt}

Evaluate ALL criteria now. Write verdict.json as your final action."""


# Injected before any page script runs, so the counters see the app's very first frame.
# This is the liveness/audio channel: an app that swallows its own exceptions produces no
# pageerror, so "console_errors is empty" can never be read as "the app is running".
PROBE_INIT_SCRIPT = r"""
(() => {
  const s = {frames: 0, drawCalls: 0, errors: [],
             audio: {context_created: 0, nodes_started: 0, node_types: {}}};
  try { Object.defineProperty(window, '__arena_probe', {value: s, enumerable: false}); }
  catch (e) { window.__arena_probe = s; }

  // Real requestAnimationFrame ticks — a game loop that throws stops incrementing this.
  const raf = window.requestAnimationFrame && window.requestAnimationFrame.bind(window);
  if (raf) window.requestAnimationFrame = function (cb) {
    return raf(function (t) { s.frames++; return cb(t); });
  };

  // Draw calls — distinguishes "loop running" from "actually rendering".
  // WebGL first (3D suites)...
  const patchGL = function (proto) {
    if (!proto) return;
    ['drawArrays', 'drawElements', 'drawArraysInstanced', 'drawElementsInstanced'].forEach(function (m) {
      const orig = proto[m];
      if (typeof orig === 'function') proto[m] = function () { s.drawCalls++; return orig.apply(this, arguments); };
    });
  };
  patchGL(window.WebGLRenderingContext && WebGLRenderingContext.prototype);
  patchGL(window.WebGL2RenderingContext && WebGL2RenderingContext.prototype);
  // ...then Canvas 2D rasterization (asset-less 2D suites are forbidden from touching WebGL,
  // so without this they always read draw_calls=0 and look dead while rendering at 60fps).
  const ctx2d = window.CanvasRenderingContext2D && CanvasRenderingContext2D.prototype;
  if (ctx2d) {
    ['fillRect', 'strokeRect', 'fillText', 'strokeText', 'drawImage', 'fill', 'stroke'].forEach(function (m) {
      const orig = ctx2d[m];
      if (typeof orig === 'function') ctx2d[m] = function () { s.drawCalls++; return orig.apply(this, arguments); };
    });
  }

  // Audio: the only runtime evidence for `audio` criteria.
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) {
      const Wrapped = function () {
        const ctx = new AC(...arguments);
        s.audio.context_created++;
        try { Object.defineProperty(s.audio, '_ctx', {value: ctx, enumerable: false, configurable: true}); } catch (e) {}
        return ctx;
      };
      Wrapped.prototype = AC.prototype;
      window.AudioContext = Wrapped;
      if (window.webkitAudioContext) window.webkitAudioContext = Wrapped;
    }
    const bump = function (name) { s.audio.nodes_started++; s.audio.node_types[name] = (s.audio.node_types[name] || 0) + 1; };
    const sched = window.AudioScheduledSourceNode && AudioScheduledSourceNode.prototype;
    if (sched && typeof sched.start === 'function') {
      const os = sched.start;
      sched.start = function () { bump((this.constructor && this.constructor.name) || 'AudioNode'); return os.apply(this, arguments); };
    }
    const media = window.HTMLMediaElement && HTMLMediaElement.prototype;
    if (media && typeof media.play === 'function') {
      const op = media.play;
      media.play = function () { bump('HTMLMediaElement'); return op.apply(this, arguments); };
    }
  } catch (e) {}

  window.addEventListener('error', function (e) {
    if (s.errors.length < 20) s.errors.push('[onerror] ' + String((e && (e.message || e.error)) || e).slice(0, 300));
  });
  window.addEventListener('unhandledrejection', function (e) {
    if (s.errors.length < 20) s.errors.push('[unhandledrejection] ' + String(e && e.reason).slice(0, 300));
  });
})();
"""

# Reads the probe by explicit projection (the probe holds live objects that cannot be serialised).
PROBE_READ_JS = """() => {
  const s = window.__arena_probe;
  if (!s) return null;
  let ctx_state = null;
  try { ctx_state = s.audio && s.audio._ctx ? s.audio._ctx.state : null; } catch (e) {}
  return {
    frames: s.frames | 0,
    draw_calls: s.drawCalls | 0,
    errors: (s.errors || []).slice(0, 20),
    audio: {
      context_created: s.audio.context_created | 0,
      context_state: ctx_state,
      nodes_started: s.audio.nodes_started | 0,
      node_types: Object.assign({}, s.audio.node_types),
    },
  };
}"""

STATE_READ_JS = "()=>{try{return JSON.parse(JSON.stringify(window.__arena_state||{}))}catch(e){return{}}}"

# Errors an app caught and printed into its own UI instead of throwing, plus a
# viewport-covering overlay (stuck loading screen / error panel).
DOM_DIAG_JS = r"""() => {
  const out = {error_lines: [], blocking_overlay: null, overlay_candidates: [], visible_text_head: []};
  const body = document.body;
  if (!body) return out;
  const lines = (body.innerText || '').slice(0, 20000).split('\n').map(l => l.trim()).filter(Boolean);
  out.visible_text_head = lines.slice(0, 10).map(l => l.slice(0, 160));
  const errRx = /(error|exception|failed|failure|cannot read|is not a (constructor|function)|is not defined|undefined is not|traceback|加载失败|错误)/i;
  out.error_lines = lines.filter(l => errRx.test(l)).slice(0, 10).map(l => l.slice(0, 240));
  const stuckRx = /(loading|initializ|please wait|加载|载入|error|failed)/i;
  const vw = Math.max(1, innerWidth * innerHeight);
  for (const el of body.querySelectorAll('*')) {
    const tag = el.tagName;
    if (tag === 'CANVAS' || tag === 'SCRIPT' || tag === 'STYLE' || tag === 'LINK') continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') < 0.5) continue;
    if (cs.position !== 'fixed' && cs.position !== 'absolute') continue;
    const r = el.getBoundingClientRect();
    const cov = (r.width * r.height) / vw;
    if (cov < 0.25) continue;
    const text = (el.innerText || '').trim();
    if (!text) continue;
    const bg = cs.backgroundColor || '';
    const transparent = bg === 'transparent' || /rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*0(\.0+)?\s*\)/.test(bg);
    const rec = {tag: tag.toLowerCase(), id: el.id || null, coverage_pct: Math.round(cov * 100),
                 pointer_events: cs.pointerEvents, transparent_bg: transparent,
                 text: text.slice(0, 300)};
    // A HUD overlay is transparent and click-through; a blocker paints over the app.
    const blocking = (!transparent && cs.pointerEvents !== 'none' && cov >= 0.45) ||
                     (stuckRx.test(text) && cov >= 0.25 && !transparent);
    if (blocking) {
      if (!out.blocking_overlay || rec.coverage_pct > out.blocking_overlay.coverage_pct) out.blocking_overlay = rec;
    } else if (out.overlay_candidates.length < 2) {
      out.overlay_candidates.push(rec);
    }
  }
  return out;
}"""

# Which GL implementation the browser actually got. Uses a throwaway context so it works even
# for apps that never create one, and reports `software` from the renderer string — SwiftShader
# and llvmpipe are the two software backends Chromium falls back to.
HOST_GL_JS = """() => {
  try {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl2') || c.getContext('webgl');
    if (!gl) return { available: false };
    const d = gl.getExtension('WEBGL_debug_renderer_info');
    const renderer = d ? gl.getParameter(d.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
    const vendor = d ? gl.getParameter(d.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR);
    const r = String(renderer || '');
    const soft = /swiftshader|llvmpipe|software|angle \\(google/i.test(r);
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return { available: true, renderer: r, vendor: String(vendor || ''), software: soft,
             max_texture_size: gl.getParameter(gl.MAX_TEXTURE_SIZE) };
  } catch (e) { return { available: false, error: String(e).slice(0, 120) }; }
}"""

# Keyboard pass: Enter/Space first so title screens get dismissed before movement is tested.
KEYBOARD_SEQUENCE = ["Enter", "Space", "KeyW", "KeyA", "KeyS", "KeyD", "KeyE",
                     "ArrowUp", "ArrowLeft", "Digit1", "ShiftLeft"]


def _diff_state(before: dict, after: dict) -> dict:
    keys = set(list(before.keys()) + list(after.keys()))
    return {k: {"before": before.get(k), "after": after.get(k)} for k in keys if before.get(k) != after.get(k)}


# How long to watch the app with no input at all, to learn which state keys move by themselves.
IDLE_BASELINE_MS = 1200


def _num(v):
    """The value as a float if it is a real number, else None. Bools are not numbers here."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _rates(diff: dict, window_ms: int) -> dict:
    """Per-second change magnitude for each key in a diff. Non-numeric keys map to None."""
    out: dict = {}
    secs = max(window_ms, 1) / 1000
    for k, ch in diff.items():
        b, a = _num(ch.get("before")), _num(ch.get("after"))
        out[k] = (abs(a - b) / secs) if (b is not None and a is not None) else None
    return out


def _attribute(diff: dict, idle_rates: dict, window_ms: int, factor: float = 3.0) -> dict:
    """Strip out state changes the app makes on its own, leaving what input plausibly caused.

    A frame counter, clock, or physics drift changes whether or not a key was pressed. Counting
    those as "input caused a change" is what made the old single `input_caused_change` flag
    uninformative: nearly every game exposes a frame counter, so the flag was true by
    construction — and false only when an app exposed no state at all, which the judge prompt
    then turned into an automatic FAIL for every criterion.

    A key that also moves during the idle window is kept only if it moved several times faster
    while input was being delivered; a non-numeric key that flips on its own is dropped, since
    there is no magnitude to compare.
    """
    out: dict = {}
    secs = max(window_ms, 1) / 1000
    for k, ch in diff.items():
        if k not in idle_rates:
            out[k] = ch
            continue
        idle = idle_rates[k]
        b, a = _num(ch.get("before")), _num(ch.get("after"))
        if idle is None or b is None or a is None:
            continue
        rate = abs(a - b) / secs
        if rate > max(idle * factor, 1e-9):
            out[k] = dict(ch, idle_rate=round(idle, 3), observed_rate=round(rate, 3))
    return out


def _image_diff(a: bytes | None, b: bytes | None) -> dict:
    """Did the rendered pixels change between two screenshots?

    Byte equality is decisive (Chromium encodes identical frames identically), so the
    boolean works with no image library. The percentage needs Pillow and is optional.
    """
    if not a or not b:
        return {"changed": None, "pct": None}
    if hashlib.sha256(a).digest() == hashlib.sha256(b).digest():
        return {"changed": False, "pct": 0.0}
    pct = None
    try:
        from PIL import Image, ImageChops  # optional dependency
        ia = Image.open(io.BytesIO(a)).convert("RGB")
        ib = Image.open(io.BytesIO(b)).convert("RGB")
        if ia.size == ib.size:
            mask = ImageChops.difference(ia, ib).convert("L").point(lambda v: 255 if v > 8 else 0)
            changed_px = mask.histogram()[255]
            pct = round(changed_px / (ia.size[0] * ia.size[1]) * 100, 2)
    except Exception:
        pass
    return {"changed": True, "pct": pct}


async def _shot(page, path: Path) -> bytes | None:
    """Screenshot to disk, returning the bytes for diffing. Never raises."""
    try:
        data = await page.screenshot(timeout=15000)
    except Exception:
        return None
    try:
        path.write_bytes(data)
    except Exception:
        pass
    return data


async def _collect_evidence(
    html_url: str,
    screenshot_dir: Path,
    model_id: str,
) -> dict:
    """Collect runtime evidence with Playwright.

    Channels, in the order the judge is told to trust them:
      - keyboard input test and mouse input test, reported SEPARATELY. 19% of criteria in this
        benchmark are mouse-driven; a keyboard-only probe made them unfalsifiable.
      - liveness: rAF ticks, WebGL draw calls, screenshot-to-screenshot pixel change.
      - dom_diag: errors the app caught and rendered into its own UI (invisible to `pageerror`).
      - audio_probe: Web Audio nodes actually started.

    Raises JudgeUnmeasurable only if the page could not be fetched at all. A page that loads
    and then crashes is measurable — that is a model failure and must be scored as one.
    """
    from playwright.async_api import async_playwright

    scene_info: dict = {}
    console_errors: list[str] = []
    asset_requests: dict[str, dict] = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=settings.playwright_headless, args=browser_launch_args()
        )
        context = await browser.new_context(
            viewport={"width": settings.playwright_viewport_width, "height": settings.playwright_viewport_height}
        )
        await context.add_init_script(PROBE_INIT_SCRIPT)
        page = await context.new_page()
        page.on("console", lambda msg: console_errors.append(f"[{msg.type}] {msg.text}") if msg.type in ("error", "warning") else None)
        page.on("pageerror", lambda err: console_errors.append(f"[pageerror] {str(err)[:300]}"))

        # Track .glb asset loading (diagnose the #1 failure mode: assets not loading)
        def _on_response(resp):
            if resp.url.endswith(".glb") or ".glb?" in resp.url:
                asset_requests[resp.url.split("?")[0]] = {"status": resp.status, "ok": resp.ok}
        def _on_request_failed(req):
            if req.url.endswith(".glb") or ".glb?" in req.url:
                asset_requests[req.url.split("?")[0]] = {"status": 0, "ok": False, "failure": req.failure}
        page.on("response", _on_response)
        page.on("requestfailed", _on_request_failed)

        # Asset-kind counts for the visual floor (glb/tex/hdri actually fetched over the wire)
        asset_kinds: dict[str, int] = {"glb": 0, "tex": 0, "hdri": 0, "audio": 0}
        def _on_any_request(req):
            kind = asset_kind(req.url)
            if kind:
                asset_kinds[kind] += 1
        page.on("request", _on_any_request)

        try:
            # domcontentloaded, NOT networkidle: a game that keeps streaming assets never goes
            # idle, and the old 60s networkidle timeout turned working apps into all-FAIL runs.
            resp = await page.goto(html_url, wait_until="domcontentloaded", timeout=30000)
            if resp and not resp.ok:
                await browser.close()
                raise JudgeUnmeasurable("page_load", f"HTTP {resp.status} for {html_url}")
        except JudgeUnmeasurable:
            raise
        except Exception as e:
            await browser.close()
            raise JudgeUnmeasurable("page_load", f"could not load {html_url}: {e}")

        # Boot window: wait for signs of life, then settle. Never fatal.
        try:
            await page.wait_for_function(
                "() => document.querySelector('canvas') || window.__arena_state || (document.body && document.body.children.length > 1)",
                timeout=15000,
            )
        except Exception:
            pass
        await page.wait_for_timeout(4000)

        png_initial = await _shot(page, screenshot_dir / f"{model_id}_initial.png")

        # ── Scene graph / game type ──
        try:
            scene_info = await page.evaluate("""() => {
                const info = { game_type: 'unknown' };
                const canvases = document.querySelectorAll('canvas');
                info.canvas_count = canvases.length;
                info.canvas_sizes = Array.from(canvases).map(c => ({w: c.width, h: c.height}));
                const scene = window.__arena_scene || window.scene;
                const camera = window.__arena_camera || window.camera;
                const renderer = window.__arena_renderer || window.renderer;
                const hasThree = !!(scene && scene.isScene) || !!(renderer && renderer.isWebGLRenderer);
                info.three_version = (window.THREE && window.THREE.REVISION) ? String(window.THREE.REVISION) : null;
                info.exposes_scene = !!(window.__arena_scene && window.__arena_scene.isScene);
                info.exposes_camera = !!window.__arena_camera;
                info.exposes_renderer = !!window.__arena_renderer;
                if (hasThree) {
                    info.game_type = '3d_threejs';
                    info.scene_children = scene.children ? scene.children.length : 0;
                    info.meshes = [];
                    info.lights = 0;
                    scene.traverse(obj => {
                        if (obj.isMesh) info.meshes.push({ type: obj.geometry?.type, color: obj.material?.color ? '#'+obj.material.color.getHexString() : null, pos: [+obj.position.x.toFixed(1),+obj.position.y.toFixed(1),+obj.position.z.toFixed(1)] });
                        if (obj.isLight) info.lights++;
                    });
                    if (camera) info.camera_pos = [+camera.position.x.toFixed(1),+camera.position.y.toFixed(1),+camera.position.z.toFixed(1)];
                } else if (canvases.length > 0) {
                    info.game_type = '2d_canvas';
                } else if (document.body && document.body.children.length > 0) {
                    info.game_type = 'dom';
                }
                const st = window.__arena_state;
                info.exposes_state = st !== undefined && st !== null;
                if (st) { try { info.state = JSON.parse(JSON.stringify(st)); } catch(e) { info.state = String(st); } }
                info.has_arena3d = !!window.Arena;
                info.has_arena2d = !!window.Arena2D;
                return info;
            }""")
        except Exception as e:
            scene_info = {"error_js_eval": f"JS eval failed: {e}", "game_type": "unknown"}

        # ── Errors the app swallowed into its own UI ──
        try:
            scene_info["dom_diag"] = await page.evaluate(DOM_DIAG_JS)
        except Exception as e:
            scene_info["dom_diag"] = {"error": str(e)[:200]}

        # Asset loading diagnostics (which .glb loaded vs failed)
        scene_info["asset_requests"] = asset_requests
        scene_info["assets_loaded"] = sum(1 for v in asset_requests.values() if v.get("ok"))
        scene_info["assets_failed"] = sum(1 for v in asset_requests.values() if not v.get("ok"))

        # Loader configuration diagnostics (DRACOLoader misconfig is the #1 bug)
        try:
            scene_info["loader_diag"] = await page.evaluate("""() => {
                const d = {};
                d.has_three = typeof THREE !== 'undefined';
                d.three_version = (window.THREE && window.THREE.REVISION) ? String(window.THREE.REVISION) : null;
                d.has_gltf_loader = !!(window.THREE && THREE.GLTFLoader);
                d.has_draco_loader = !!(window.THREE && THREE.DRACOLoader);
                // Scan inline scripts for DRACOLoader decoder config
                const inline = Array.from(document.querySelectorAll('script')).filter(s=>!s.src).map(s=>s.textContent).join('\\n');
                d.mentions_draco = inline.includes('DRACOLoader');
                d.sets_decoder_path = inline.includes('setDecoderPath');
                d.uses_promise_all = inline.includes('Promise.all');
                d.uses_importmap = !!document.querySelector('script[type="importmap"]');
                d.inline_chars = inline.length;
                return d;
            }""")
        except Exception as e:
            scene_info["loader_diag"] = {"error": str(e)[:100]}

        # ── Keyboard pass ──
        state_before = await _safe_eval(page, STATE_READ_JS, {})
        kb_t0 = time.monotonic()
        for key in KEYBOARD_SEQUENCE:
            try:
                await page.keyboard.down(key)
                await page.wait_for_timeout(320)
                await page.keyboard.up(key)
                await page.wait_for_timeout(120)
            except Exception:
                break
        kb_ms = int((time.monotonic() - kb_t0) * 1000)
        png_keyboard = await _shot(page, screenshot_dir / f"{model_id}_after_keyboard.png")
        state_after_kb = await _safe_eval(page, STATE_READ_JS, {})
        kb_diff_raw = _diff_state(state_before, state_after_kb)

        # ── Idle baseline: which keys move with no input at all? ──
        # Taken here, between the two input passes, so the game is already past any title
        # screen the keyboard pass dismissed — i.e. the same regime the mouse pass will see.
        await page.wait_for_timeout(IDLE_BASELINE_MS)
        state_idle = await _safe_eval(page, STATE_READ_JS, {})
        png_idle = await _shot(page, screenshot_dir / f"{model_id}_idle_baseline.png")
        idle_diff = _diff_state(state_after_kb, state_idle)
        idle_rates = _rates(idle_diff, IDLE_BASELINE_MS)
        kb_diff = _attribute(kb_diff_raw, idle_rates, kb_ms or 1)

        # ── Mouse pass (click / hover / drag / wheel / right-click / pointer lock) ──
        mouse_ops: list[str] = []
        pointer_lock = None
        mouse_t0 = time.monotonic()
        try:
            centre = await page.evaluate("""() => {
                let best = null, area = -1;
                for (const c of document.querySelectorAll('canvas')) {
                    const r = c.getBoundingClientRect();
                    if (r.width * r.height > area) { area = r.width * r.height; best = r; }
                }
                if (!best || area <= 0) return {x: Math.floor(innerWidth/2), y: Math.floor(innerHeight/2), canvas: false};
                return {x: Math.floor(best.left + best.width/2), y: Math.floor(best.top + best.height/2), canvas: true};
            }""")
            cx, cy = int(centre["x"]), int(centre["y"])
            scene_info["mouse_target"] = {"x": cx, "y": cy, "on_canvas": bool(centre.get("canvas"))}

            await page.mouse.move(cx, cy); mouse_ops.append(f"move({cx},{cy})")
            await page.wait_for_timeout(150)
            await page.mouse.click(cx, cy); mouse_ops.append("click")
            await page.wait_for_timeout(500)
            # Pointer lock is requested by the app on click; FPS games gate all input behind it.
            pointer_lock = await _safe_eval(page, "() => !!document.pointerLockElement", None)
            await page.mouse.move(cx + 140, cy + 70, steps=10); mouse_ops.append("mouse_look")
            await page.wait_for_timeout(200)
            await page.mouse.move(cx - 120, cy - 70)
            await page.mouse.down()
            await page.mouse.move(cx + 120, cy + 70, steps=12)
            await page.mouse.up(); mouse_ops.append("drag")
            await page.wait_for_timeout(300)
            await page.mouse.wheel(0, -300); mouse_ops.append("wheel")
            await page.wait_for_timeout(250)
            await page.mouse.click(cx, cy, button="right"); mouse_ops.append("right_click")
            await page.wait_for_timeout(300)
            if pointer_lock is False:
                pointer_lock = await _safe_eval(page, "() => !!document.pointerLockElement", None)
        except Exception as e:
            scene_info["mouse_error"] = str(e)[:200]
        mouse_ms = int((time.monotonic() - mouse_t0) * 1000)

        png_mouse = await _shot(page, screenshot_dir / f"{model_id}_after_mouse.png")
        state_after_mouse = await _safe_eval(page, STATE_READ_JS, {})
        mouse_diff_raw = _diff_state(state_idle, state_after_mouse)
        mouse_diff = _attribute(mouse_diff_raw, idle_rates, mouse_ms or 1)

        # Pixel evidence, for apps that expose no __arena_state at all. Only meaningful when
        # the idle window did NOT change pixels — a self-animating scene changes them regardless.
        idle_px = _image_diff(png_keyboard, png_idle)
        scene_info["input"] = {
            "keyboard": {"keys_pressed": KEYBOARD_SEQUENCE, "caused_change": len(kb_diff) > 0,
                         "state_diff": kb_diff, "state_diff_unattributed": kb_diff_raw,
                         "window_ms": kb_ms, "pixels_changed": _image_diff(png_initial, png_keyboard)["changed"]},
            "mouse": {"ops": mouse_ops, "caused_change": len(mouse_diff) > 0,
                      "state_diff": mouse_diff, "state_diff_unattributed": mouse_diff_raw,
                      "window_ms": mouse_ms, "pointer_lock_acquired": pointer_lock,
                      "pixels_changed": _image_diff(png_idle, png_mouse)["changed"]},
            "self_advancing": {"keys": sorted(idle_diff.keys()), "window_ms": IDLE_BASELINE_MS,
                               "diff": idle_diff, "pixels_changed": idle_px["changed"],
                               "note": "These keys/pixels move with no input, so they are excluded "
                                       "from the input attribution above."},
        }
        scene_info["keyboard_caused_change"] = len(kb_diff) > 0
        scene_info["mouse_caused_change"] = len(mouse_diff) > 0
        scene_info["exposes_no_state"] = not state_before and not state_after_mouse
        # Legacy field names kept so older consumers keep working.
        scene_info["state_before_input"] = state_before
        scene_info["state_after_input"] = state_after_mouse
        scene_info["state_diff"] = _diff_state(state_before, state_after_mouse)
        scene_info["input_caused_change"] = bool(kb_diff) or bool(mouse_diff)

        # ── Liveness: idle window with no input at all ──
        probe_t1 = await _safe_eval(page, PROBE_READ_JS, None)
        state_t1 = await _safe_eval(page, STATE_READ_JS, {})
        png_2s = await _shot(page, screenshot_dir / f"{model_id}_after_2s.png")
        await page.wait_for_timeout(1500)
        probe_t2 = await _safe_eval(page, PROBE_READ_JS, None)
        state_t2 = await _safe_eval(page, STATE_READ_JS, {})
        png_2s_b = await _shot(page, screenshot_dir / f"{model_id}_liveness_b.png")

        time_diff = _diff_state(state_t1, state_t2)
        frames_delta = draw_delta = None
        if probe_t1 and probe_t2:
            frames_delta = probe_t2["frames"] - probe_t1["frames"]
            draw_delta = probe_t2["draw_calls"] - probe_t1["draw_calls"]
        pix_frame = _image_diff(png_2s, png_2s_b)
        pix_load = _image_diff(png_initial, png_2s)

        liveness = {
            "window_ms": 1500,
            "frames_delta": frames_delta,
            "fps_estimate": round(frames_delta / 1.5, 1) if isinstance(frames_delta, int) else None,
            "draw_calls_delta": draw_delta,
            "drawing": (draw_delta > 0) if isinstance(draw_delta, int) else None,
            "state_advancing": len(time_diff) > 0,
            "pixels_changed_between_frames": pix_frame["changed"],
            "pixel_change_pct": pix_frame["pct"],
            "pixels_changed_since_load": pix_load["changed"],
        }
        if frames_delta == 0 and not liveness["state_advancing"]:
            liveness["verdict"] = "frozen"
        elif frames_delta == 0:
            liveness["verdict"] = "no_render_loop"
        elif pix_frame["changed"] is False:
            liveness["verdict"] = "looping_but_static_image"
        elif liveness["state_advancing"]:
            liveness["verdict"] = "rendering_and_advancing"
        else:
            liveness["verdict"] = "rendering"

        # ── Was this host even capable of measuring frame rate? ──
        # Software WebGL caps a modest GLB scene at well under 10 FPS regardless of how the app
        # is written, so an fps number measured on SwiftShader says nothing about the code.
        host_gl = await _safe_eval(page, HOST_GL_JS, None) or {}
        software = bool(host_gl.get("software"))
        liveness["fps_is_host_limited"] = software
        liveness["fps_measurable"] = not software
        if software:
            liveness["fps_note"] = (
                f"Host WebGL is software-rendered ({host_gl.get('renderer')}). Frame rate here is a "
                "property of the judge machine, not of the app: do NOT fail performance criteria on "
                "fps_estimate. draw_calls_delta and frames_delta > 0 are still valid liveness signals."
            )
        scene_info["host_gl"] = host_gl
        scene_info["liveness"] = liveness
        scene_info["time_state_diff"] = time_diff
        scene_info["state_final"] = state_t2
        # Kept for prompt/consumer compatibility, now backed by real frame counters.
        scene_info["game_loop_running"] = bool(frames_delta) or len(time_diff) > 0

        probe = probe_t2 or probe_t1 or {}
        scene_info["audio_probe"] = probe.get("audio", {"context_created": 0, "nodes_started": 0, "node_types": {}})
        scene_info["probe_errors"] = probe.get("errors", [])
        scene_info["console_errors"] = (console_errors + probe.get("errors", []))[:25]

        # HTML info
        try:
            scene_info["html_info"] = await page.evaluate("""()=>{
                const s=document.querySelectorAll('script');
                const inline=Array.from(s).filter(x=>!x.src);
                return {scripts:s.length, inline_chars:inline.reduce((a,x)=>a+x.textContent.length,0),
                    externals:Array.from(s).filter(x=>x.src).map(x=>x.src), title:document.title};
            }""")
        except Exception:
            pass

        # ── Visual floor (separate evidence axis — NEVER folded into criterion scores) ──
        # Catches the Goodhart hole a functional-only pipeline leaves open: a plane+box page
        # with honest telemetry. Three tiers (sub-floor / normal / anchor-class) + garish
        # reverse flag. Browser-side decode, no image library, no LLM cost.
        try:
            scene_info["visual_floor"] = await _visual_floor(page, asset_kinds)
        except Exception as e:
            scene_info["visual_floor"] = {"error": str(e)[:200]}

        await browser.close()
    return scene_info


async def _visual_floor(page, asset_kinds: dict) -> dict:
    """Screenshot → browser-decoded pixel stats → three-tier floor classification."""
    try:
        shot = await page.screenshot(type="jpeg", quality=80, timeout=15000)
    except Exception:
        return {"error": "screenshot failed"}
    stats = await page.evaluate(VISUAL_STATS_JS, base64.b64encode(shot).decode())
    tier, notes = classify(asset_kinds, stats)
    return {"tier": tier, "notes": notes, "assets": dict(asset_kinds), **stats}


async def _safe_eval(page, expr: str, default):
    try:
        return await page.evaluate(expr)
    except Exception:
        return default


_MOUSE_WORDS = re.compile(
    r"\bmouse|\bclick(s|ed|ing)?\b|\bdrag|\bhover|\baim(ing)?\b|raycast|pointer|\bwheel\b|"
    r"\bscroll|right[- ]click|left[- ]click|鼠标|点击|拖", re.I)
_KEY_WORDS = re.compile(
    r"\bWASD\b|\barrow key|\bkeys?\b|\bkeyboard\b|\bpress(es|ed|ing)?\b|\bhold\b|\bhotkey|"
    r"\bSpace\b|\bEnter\b|\bTab\b|\bShift\b|\bKey[A-Z]\b|\bDigit\d\b|\b[WASDQE]\b|键盘|按键", re.I)


def _normalise_criteria(criteria: list[dict]) -> list[dict]:
    """Give every criterion the fields the judge prompt routes on.

    Two things are unified here, at the one point where criteria reach the judge:

    `check_type` — 76 suites spell it that way, 5 spell it `evidence_channel`, and LLM-generated
    criteria use a third, smaller vocabulary. The prompt's channel table keys on `check_type`, so
    without this the table silently did not apply to the criteria that used the other name.

    `input_modality` — which input the judge has to drive in order to test the criterion: keys, the
    mouse, or either. Derived from the wording here rather than left to the judge to infer, because
    the evidence now has separate `keyboard_caused_change` and `mouse_caused_change` channels and
    picking the wrong one is exactly the mistake that made mouse-driven criteria unfalsifiable.
    Annotated on every criterion, not just the interaction ones: plenty of `visual` and
    `scene_graph` criteria read "place the part, then verify the glow", where the channel to read is
    visual but the action to perform is still a click.
    """
    out = []
    for c in criteria:
        c = dict(c)
        ct = c.get("check_type") or c.get("evidence_channel") or "scene_graph"
        c["check_type"] = CHECK_TYPE_ALIASES.get(ct, ct)
        blob = f"{c.get('description', '')} {c.get('verification_hint', '')}"
        has_mouse, has_key = bool(_MOUSE_WORDS.search(blob)), bool(_KEY_WORDS.search(blob))
        c["input_modality"] = ("both" if has_mouse and has_key else
                               "mouse" if has_mouse else
                               "keyboard" if has_key else "unspecified")
        out.append(c)
    return out


def _build_evidence_brief(scene_info: dict) -> str:
    """Compress the (potentially 100KB+) scene_info into a compact evidence brief that can be
    embedded directly in the judge prompt. This lets the judge evaluate from the brief without
    reading the huge scene_info.json — the main cause of the judge exhausting its context and
    failing to write verdict.json.

    Keeps the signals that actually drive judgments: game type, the input/liveness/dom/audio
    channels, asset loading, console errors, and the state before/after/diff (the key evidence
    for state-based criteria). Heavy fields (the full mesh list) are dropped; long state values
    are truncated.
    """
    import json as _json

    def _trim_state(st):
        if not isinstance(st, dict):
            return st
        out = {}
        for k, v in st.items():
            s = v if not isinstance(v, (dict, list)) else _json.dumps(v, ensure_ascii=False)
            s = str(s)
            out[k] = s if len(s) <= 120 else s[:117] + "..."
        return out

    dom = scene_info.get("dom_diag") or {}
    brief = {
        "game_type": scene_info.get("game_type"),
        "input": scene_info.get("input") or {
            "keyboard_caused_change": scene_info.get("keyboard_caused_change"),
            "mouse_caused_change": scene_info.get("mouse_caused_change"),
        },
        "liveness": scene_info.get("liveness"),
        "audio_probe": scene_info.get("audio_probe"),
        "assets": {
            "loaded": scene_info.get("assets_loaded"),
            "failed": scene_info.get("assets_failed"),
            "loader_diag": scene_info.get("loader_diag"),
        },
        "console_errors": [e for e in (scene_info.get("console_errors") or [])
                           if "error" in str(e).lower()][:6],
        "dom_diag": {
            "blocking_overlay": dom.get("blocking_overlay"),
            "error_lines": (dom.get("error_lines") or [])[:5],
        },
        "state_before_input": _trim_state(scene_info.get("state_before_input")),
        "state_after_input": _trim_state(scene_info.get("state_after_input")),
        "state_diff": scene_info.get("state_diff"),
        "self_advancing": scene_info.get("self_advancing"),
    }
    return _json.dumps(brief, ensure_ascii=False)


async def _run_deterministic_fusion(
    html_url: str, criteria: list[dict], scene_info: dict
) -> dict[str, dict]:
    """Run deterministic assertions + telemetry checks on a fresh page.

    Returns {criterion_id: {deterministic_verdict, assertion_results, telemetry_mismatches}}.
    Respects ARENA_DISABLE_FUSION=1 (returns empty dict = no fusion).
    """
    if os.environ.get("ARENA_DISABLE_FUSION") == "1":
        return {}

    # Lazy import to avoid circular deps and keep judge.py importable without playwright
    try:
        from probe_longhorizon.assert_engine import run_assertion, run_criterion_assertions
        from probe_longhorizon.telemetry_check import run_all_checks
    except ImportError:
        log.warning("assert_engine/telemetry_check not importable; fusion disabled")
        return {}

    # Check if any criterion has deterministic assertions
    has_det = any(
        any(a.get("mode") == "deterministic" for a in (c.get("assertions") or []))
        for c in criteria
    )
    if not has_det:
        return {}

    fusion_results: dict[str, dict] = {}
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=settings.playwright_headless, args=browser_launch_args()
            )
            page = await (await browser.new_context(
                viewport={"width": settings.playwright_viewport_width,
                          "height": settings.playwright_viewport_height}
            )).new_page()
            try:
                resp = await page.goto(html_url, wait_until="domcontentloaded", timeout=30000)
                if resp and not resp.ok:
                    await browser.close()
                    return {}
                await page.wait_for_timeout(3000)

                # Run deterministic assertions per criterion
                for c in criteria:
                    det_assertions = [a for a in (c.get("assertions") or [])
                                      if a.get("mode") == "deterministic"]
                    if not det_assertions:
                        continue
                    # 每条断言重载页面拿干净初始状态：断言 setup 会真的把游戏玩起来
                    # （按键、等待数秒），在同一页面顺序跑会累积状态——前面断言把游戏
                    # 玩到 game_over，后面的 lives 断言读到 lives=0，把"初始状态"假设
                    # 的判据全部冤判（ez_breakout 实跑实测：lives (0,0)、score (30,30)
                    # 都是残局读数）。与 det_runner/golden_replay 的逐条新页面语义对齐。
                    sub_verdicts = []
                    for a in det_assertions:
                        await page.goto(html_url, wait_until="domcontentloaded", timeout=30000)
                        await page.wait_for_timeout(3000)
                        sub_verdicts.append(await run_assertion(page, a))
                    verdicts = [s["verdict"] for s in sub_verdicts]
                    agg = ("FAIL" if "FAIL" in verdicts
                           else "PASS" if all(v == "PASS" for v in verdicts)
                           else "UNVERIFIED")
                    fusion_results[c["id"]] = {
                        "deterministic_verdict": agg,
                        "assertion_results": sub_verdicts,
                    }

                # A software renderer turns every time-sensitive assertion into UNVERIFIED,
                # which hands those criteria straight back to the LLM. Say so: silently losing
                # the deterministic channel is the exact failure this path exists to prevent.
                soft = [r.get("renderer") for f in fusion_results.values()
                        for r in f.get("assertion_results", [])
                        if str(r.get("reason") or "").startswith("software_renderer")]
                if soft:
                    log.warning(
                        f"Deterministic fusion ran on software WebGL ({soft[0]}): {len(soft)} "
                        "time-sensitive assertion(s) UNVERIFIED, those verdicts fall back to the LLM."
                    )

                # Run telemetry checks
                state = scene_info.get("state") or scene_info.get("state_final") or {}
                state_before = scene_info.get("state_before_input") or {}
                state_after = scene_info.get("state_after_input") or {}
                mismatches = run_all_checks(scene_info, state, state_before, state_after)
                if mismatches:
                    mismatch_checks = [m for m in mismatches
                                       if m.get("verdict") == "telemetry_mismatch"]
                    if mismatch_checks:
                        # Fields invalidated by each mismatch. Generalized C1 names the exact
                        # field it caught (telemetry_check.py puts it in `field`) — use that
                        # first. The hardcoded known-name sets remain only as fallback for
                        # mismatch shapes that carry no `field` (legacy C1 path, C2 motion).
                        _POS_FIELDS = {"player_position", "player_pos", "cue_ball_pos", "boat_pos", "walker_pos"}
                        _MOTION_FIELDS = {"speed_kmh", "speed", "ball_vel", "player_vel"}
                        _TELEMETRY_FIELD_MAP = {
                            "C1_position_consistency": _POS_FIELDS,
                            "C2_motion_pixels": _MOTION_FIELDS,
                        }
                        invalidated_fields: set[str] = set()
                        for mc in mismatch_checks:
                            fld = (mc.get("field") or "").split(".")[0]
                            if fld:
                                invalidated_fields.add(fld)
                            else:
                                invalidated_fields |= _TELEMETRY_FIELD_MAP.get(mc.get("check", ""), set())

                        # Walk ALL criteria, not just the ones that already have deterministic
                        # fusion entries: a criterion whose assertions read a fabricated field
                        # must FAIL even if none of its assertions are deterministic.
                        for c in criteria:
                            cid = c["id"]
                            crit_fields = {(a.get("field") or "").split(".")[0]
                                           for a in (c.get("assertions") or []) if a.get("field")}
                            if not (crit_fields & invalidated_fields):
                                continue
                            fdata = fusion_results.setdefault(cid, {"assertion_results": []})
                            fdata["telemetry_mismatches"] = mismatch_checks
                            fdata["deterministic_verdict"] = "FAIL"
                            fdata["failure_category"] = "telemetry_mismatch"

            finally:
                await browser.close()
    except Exception as e:
        log.warning(f"Deterministic fusion failed (non-fatal): {type(e).__name__}: {e}")
        return {}

    return fusion_results


def _fuse_verdicts(
    llm_results: list[dict], fusion: dict[str, dict]
) -> list[dict]:
    """Merge LLM judge results with deterministic fusion data.

    Rules:
    - If fusion has a deterministic_verdict for a criterion:
      - deterministic FAIL → final FAIL (overrides LLM PASS)
      - deterministic PASS + LLM FAIL → disputed=True, final = PASS (deterministic wins)
      - deterministic UNVERIFIED → final = LLM verdict (deterministic abstains)
    - telemetry_mismatch → final FAIL regardless
    - LLM opinion always preserved as judge_opinion field

    disputed 是双向的审计标记（协议 §6.4），不改判结论，仅供 report 单列、人审抽检：
      - det PASS ∧ LLM FAIL → disputed（确定性通道证明通过，LLM 可能看走眼）
      - det FAIL ∧ LLM PASS → disputed（确定性通道证明失败，LLM 可能被伪造遥测骗过）
    """
    if not fusion:
        return llm_results

    fused = []
    for row in llm_results:
        cid = row["criterion_id"]
        f = fusion.get(cid)
        if not f:
            fused.append(row)
            continue

        det_v = f["deterministic_verdict"]
        llm_passed = row["passed"]
        new_row = dict(row)
        new_row["judge_opinion"] = {"passed": llm_passed,
                                     "confidence": row.get("confidence"),
                                     "reasoning": row.get("reasoning", "")[:500]}
        new_row["deterministic_verdict"] = det_v
        new_row["assertion_results"] = f.get("assertion_results", [])

        if f.get("telemetry_mismatches"):
            new_row["passed"] = False
            new_row["failure_category"] = "telemetry_mismatch"
            new_row["disputed"] = bool(llm_passed)  # LLM said pass but telemetry caught cheat
        elif det_v == "FAIL":
            new_row["passed"] = False
            # det FAIL ∧ LLM PASS 同样打 disputed（双向对称，协议 §6.4）：结论仍是 FAIL，
            # 标记只把"LLM 与确定性通道结论相反"的行暴露给人审抽检，不改判。
            new_row["disputed"] = bool(llm_passed)
            if not new_row.get("failure_category"):
                new_row["failure_category"] = "deterministic_fail"
        elif det_v == "PASS":
            new_row["passed"] = True
            new_row["disputed"] = not llm_passed  # LLM said fail but deterministic passed
        else:  # UNVERIFIED
            new_row["disputed"] = False
            # LLM verdict stands

        fused.append(new_row)
    return fused


def judge_prompt_hash(prompt) -> str:
    """sha1[:12] over the exact prompt text sent to the judge.

    Accepts a plain prompt string or a messages list; a list is hashed as a
    deterministic role+content concatenation so the same conversation always
    produces the same hash.
    """
    if isinstance(prompt, str):
        text = prompt
    else:
        text = "\n".join(f"{m.get('role', '')}\n{m.get('content', '')}" for m in prompt)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def _judge_model_id(harness: HarnessSpec, harness_id: str) -> str:
    """Model identifier the judge CLI actually runs with: the `-m` value from the
    harness args, else the harness id itself (harness uses its built-in default model)."""
    args = harness.args_template
    if "-m" in args:
        idx = args.index("-m")
        if idx + 1 < len(args):
            return args[idx + 1]
    return harness_id


async def judge_run(
    html_url: str,
    criteria: list[dict],
    prompt: str,
    model_id: str,
    screenshot_dir: Path,
    sandbox_html_path: Path,
    judge_harness_id: str = "qwencli+qwen3.7-plus",
    on_step: Callable[[dict], Awaitable[None]] | None = None,
    timeout: int | None = None,
    provenance: dict | None = None,
) -> list[dict]:
    """Run judge: collect static evidence, start browser server, spawn CLI agent to play + evaluate."""

    async def _emit(info: dict):
        if on_step:
            await on_step(info)

    effective_timeout = timeout or settings.judge_timeout

    # Create judge workspace
    judge_dir = screenshot_dir.parent / f"judge_{model_id}"
    judge_dir.mkdir(parents=True, exist_ok=True)
    judge_screenshots = judge_dir / "screenshots"
    judge_screenshots.mkdir(parents=True, exist_ok=True)

    # ── Step 1: Static evidence collection ──
    await _emit({"step": 0, "action": "collecting_evidence", "detail": "Taking screenshots and collecting scene info"})
    # Raises JudgeUnmeasurable if the page could not be fetched at all. A page that loads and
    # then breaks is measurable and must be scored — only harness failure escapes here.
    scene_info = await _collect_evidence(html_url, judge_screenshots, model_id)

    # Write static evidence files
    (judge_dir / "scene_info.json").write_text(json.dumps(scene_info, indent=2, default=str))
    (judge_dir / "criteria.json").write_text(json.dumps(_normalise_criteria(criteria), indent=2))
    if sandbox_html_path.exists():
        shutil.copy2(sandbox_html_path, judge_dir / "index.html")

    # Copy browser_tool.py to judge workspace
    if BROWSER_TOOL_SRC.exists():
        shutil.copy2(BROWSER_TOOL_SRC, judge_dir / "browser_tool.py")

    # Write ./bt wrapper so judge agent can use browser_tool with correct python (has playwright)
    bt_wrapper = judge_dir / "bt"
    venv_py = Path(__file__).parent.parent.parent / ".venv" / "bin" / "python3"
    bt_python = str(venv_py) if venv_py.exists() else sys.executable
    bt_wrapper.write_text(f"#!/bin/sh\nexec {bt_python} \"$(dirname \"$0\")/browser_tool.py\" \"$@\"\n")
    bt_wrapper.chmod(0o755)

    await _emit({"step": 1, "action": "evidence_collected",
                 "detail": (f"Game type: {scene_info.get('game_type','?')}, "
                            f"screenshots: {len(list(judge_screenshots.glob('*.png')))}, "
                            f"keyboard_changed_state: {scene_info.get('keyboard_caused_change')}, "
                            f"mouse_changed_state: {scene_info.get('mouse_caused_change')}, "
                            f"liveness: {(scene_info.get('liveness') or {}).get('verdict')}")})

    # ── Step 1.5: Deterministic fusion (fresh page, independent of LLM judge) ──
    fusion_data = await _run_deterministic_fusion(html_url, criteria, scene_info)
    if fusion_data:
        await _emit({"step": 1, "action": "deterministic_fusion",
                     "detail": f"{len(fusion_data)} criteria have deterministic verdicts"})

    # ── Step 2: Start browser server for dynamic testing ──
    browser_proc = None
    try:
        await _emit({"step": 2, "action": "starting_browser_server", "detail": f"Opening {html_url} in headless browser"})

        env = os.environ.copy()
        env["PATH"] = f"{Path.home()}/.local/bin:{Path.home()}/.kimi-code/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:{env.get('PATH', '')}"
        env["PYTHONUNBUFFERED"] = "1"

        # Use venv python explicitly (sys.executable may point to system python in uvicorn)
        venv_python = Path(__file__).parent.parent.parent / ".venv" / "bin" / "python3"
        python_exe = str(venv_python) if venv_python.exists() else sys.executable
        log.info(f"Browser server launch: python={python_exe}, cwd={judge_dir}")

        browser_proc = await asyncio.create_subprocess_exec(
            python_exe, "browser_tool.py", "--server", html_url,
            cwd=str(judge_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )

        # Wait for server to start (read first line of stdout = JSON with port)
        try:
            first_line = await asyncio.wait_for(browser_proc.stdout.readline(), timeout=20)
            if not first_line.strip():
                # Empty line — check stderr for errors
                err_line = await asyncio.wait_for(browser_proc.stderr.readline(), timeout=5)
                log.warning(f"Browser server empty stdout, stderr: {err_line.decode()[:200]}")
            server_info = json.loads(first_line.decode())
            log.info(f"Browser server started: {server_info}")
            await _emit({"step": 2, "action": "browser_server_ready", "detail": f"Port: {server_info.get('port')}"})
        except Exception as e:
            log.warning(f"Browser server may not have started cleanly: {e}")
            # Continue anyway — the port file might still be written

        # Give it a moment to fully initialize
        await asyncio.sleep(2)

    except Exception as e:
        log.warning(f"Failed to start browser server: {e}")
        browser_proc = None

    # ── Step 3: Spawn CLI agent as judge ──
    harness = get_harness_spec(judge_harness_id) or get_harness_spec("qwencli+qwen3.7-plus")
    if harness is None:
        raise JudgeUnmeasurable("binary_missing", "No judge harness is configured")
    binary = harness.binary
    judge_prompt = JUDGE_PROMPT.format(prompt=prompt)
    # Embed the compact evidence brief so the judge need not read the huge scene_info.json
    judge_prompt = judge_prompt.replace("<<EVIDENCE_BRIEF>>", _build_evidence_brief(scene_info))

    # Provenance for the judge_results rows the caller will persist: which model and
    # which exact prompt produced this judgment.
    if provenance is not None:
        provenance["judge_model"] = _judge_model_id(harness, judge_harness_id)
        provenance["judge_prompt_hash"] = judge_prompt_hash(judge_prompt)

    args = list(harness.args_template)
    if "-p" in args:
        idx = args.index("-p")
        args.insert(idx + 1, judge_prompt)
    elif "--prompt" in args:
        idx = args.index("--prompt")
        args.insert(idx + 1, judge_prompt)
    else:
        args.append(judge_prompt)

    agent_env = os.environ.copy()
    agent_env["PATH"] = f"{Path.home()}/.local/bin:{Path.home()}/.kimi-code/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:{agent_env.get('PATH', '')}"
    agent_env["QWEN_CODE_SUPPRESS_YOLO_WARNING"] = "1"

    await _emit({"step": 3, "action": "starting_judge_agent", "detail": f"Spawning {binary} as judge agent with browser control"})

    stderr_text = ""
    try:
        proc = await asyncio.create_subprocess_exec(
            binary, *args,
            cwd=str(judge_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=agent_env,
        )
        if model_id:
            from app.services.executor import _running_procs
            _running_procs[f"judge_{model_id}"] = proc

        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=effective_timeout)
        stdout_text = stdout.decode(errors="replace")
        stderr_text = stderr.decode(errors="replace")
        await _emit({"step": 4, "action": "judge_agent_done",
                     "detail": f"Exit code: {proc.returncode}, stdout: {len(stdout_text)} chars"})

    # Every path below is a HARNESS failure, not a model failure. Each used to return
    # "all criteria FAIL", which the orchestrator stored as a 0.0 the model never earned.
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        await _emit({"step": 4, "action": "judge_timeout", "detail": f"Judge timed out after {effective_timeout}s"})
        _cleanup_browser(browser_proc, judge_dir)
        # A judge that finished its verdict and then hung is still usable.
        salvaged = _read_verdict_file(judge_dir / "verdict.json", criteria)
        if salvaged is not None:
            salvaged = _fuse_verdicts(salvaged, fusion_data)
            await _emit({"step": 5, "action": "verdict_salvaged_after_timeout",
                         "detail": f"{sum(1 for r in salvaged if r['passed'])}/{len(salvaged)} passed"})
            return salvaged
        raise JudgeUnmeasurable("timeout", f"judge agent exceeded {effective_timeout}s with no verdict")
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        _cleanup_browser(browser_proc, judge_dir)
        raise JudgeUnmeasurable("cancelled", "run was cancelled before the judge produced a verdict")
    except FileNotFoundError:
        _cleanup_browser(browser_proc, judge_dir)
        raise JudgeUnmeasurable("binary_missing", f"judge binary {binary!r} not found on PATH")
    finally:
        if model_id:
            from app.services.executor import _running_procs
            _running_procs.pop(f"judge_{model_id}", None)

    # ── Step 4: Parse verdict ──
    _cleanup_browser(browser_proc, judge_dir)

    results = _read_verdict_file(judge_dir / "verdict.json", criteria)
    if results is not None:
        results = _fuse_verdicts(results, fusion_data)
        await _emit({"step": 5, "action": "verdict_parsed",
                     "detail": f"{sum(1 for r in results if r['passed'])}/{len(results)} passed"})
        return results

    # Fallback: try to extract from stdout
    log.warning("verdict.json not found or unparseable, trying stdout")
    results = _extract_verdict_from_text(stdout_text, criteria)
    if results is not None:
        results = _fuse_verdicts(results, fusion_data)
        await _emit({"step": 5, "action": "verdict_parsed_from_stdout",
                     "detail": f"{sum(1 for r in results if r['passed'])}/{len(results)} passed"})
        return results

    # No verdict anywhere. Before calling this a judge failure, look for the real cause —
    # "Not logged in · Please run /login" used to be recorded as 10/10 criteria failed.
    combined = f"{stdout_text}\n{stderr_text}"
    infra = detect_infra_failure(combined)
    if infra:
        kind, line = infra
        await _emit({"step": 5, "action": "judge_infra_failure", "detail": f"{kind}: {line}"})
        raise JudgeUnmeasurable(kind, line)
    raise JudgeUnmeasurable(
        "no_verdict",
        f"judge exited {proc.returncode} without a parseable verdict; tail: {combined.strip()[-600:]}",
    )


def _read_verdict_file(verdict_path: Path, criteria: list[dict]) -> list[dict] | None:
    """Parse verdict.json into result rows, or None if absent/unusable."""
    if not verdict_path.exists():
        return None
    try:
        verdict = json.loads(verdict_path.read_text())
    except (json.JSONDecodeError, OSError) as e:
        log.warning(f"verdict.json unusable: {e}")
        return None
    if not isinstance(verdict, list):
        return None
    rows = _build_results(verdict, criteria)
    # All rows filler = the judge wrote a file but judged nothing.
    if not any(r["evidence_type"] == "agent_judgment" for r in rows):
        return None
    return rows


def _build_results(arr: list, criteria: list[dict]) -> list[dict]:
    """Normalise raw verdict entries and mark unjudged criteria as not_evaluated.

    Filler rows use evidence_type=not_evaluated so scoring keeps them for traceability but
    leaves them OUT of the denominator — an unjudged criterion is not a failed criterion.
    """
    results = []
    for v in arr:
        if not isinstance(v, dict) or not v.get("criterion_id"):
            continue
        results.append({
            "criterion_id": v.get("criterion_id", ""),
            "passed": bool(v.get("passed", False)),
            "confidence": v.get("confidence", 0.5),
            "failure_category": v.get("failure_category", "none" if v.get("passed") else "unknown"),
            "evidence_type": "agent_judgment",
            "evidence_text": None,
            "judge_reasoning": v.get("reasoning", v.get("judge_reasoning", "")),
        })
    judged_ids = {r["criterion_id"] for r in results}
    for c in criteria:
        if c["id"] not in judged_ids:
            results.append({"criterion_id": c["id"], "passed": False, "confidence": 0.0,
                            "failure_category": None,
                            "evidence_type": EVIDENCE_NOT_EVALUATED,
                            "evidence_text": "Judge returned no verdict for this criterion",
                            "judge_reasoning": None})
    return results


def _cleanup_browser(proc, judge_dir: Path):
    """Kill browser server process and clean up port file."""
    if proc and proc.returncode is None:
        try:
            proc.terminate()
        except Exception:
            pass
    port_file = judge_dir / ".browser_port"
    if port_file.exists():
        try:
            port_file.unlink()
        except Exception:
            pass


def _extract_verdict_from_text(text: str, criteria: list[dict]) -> list[dict] | None:
    """Extract the verdict JSON array from agent stdout. None if there is none.

    Returning None (instead of the old all-FAIL list) is what keeps an unparseable judge
    run out of the score table.
    """
    import re

    if not text:
        return None

    # Strip markdown code fences so the JSON is bare
    cleaned = re.sub(r"```(?:json)?\s*", "", text)

    # Bracket-depth scan: collect every balanced top-level [...] segment
    candidates = []
    depth = 0
    start = None
    in_str = False
    esc = False
    for i, ch in enumerate(cleaned):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0 and start is not None:
                candidates.append(cleaned[start:i + 1])
                start = None

    # Prefer the candidate that parses to a list of objects with criterion_id
    best = None
    for seg in candidates:
        try:
            arr = json.loads(seg)
        except json.JSONDecodeError:
            continue
        if isinstance(arr, list) and arr and isinstance(arr[0], dict) and "criterion_id" in arr[0]:
            if best is None or len(arr) > len(best):
                best = arr
    if best is not None:
        return _build_results(best, criteria)

    return None

