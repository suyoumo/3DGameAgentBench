#!/usr/bin/env python3
"""End-to-end self-test for the arena's rendering stack and the judge's evidence collection.

Run from the repo root:  .venv/bin/python scripts/verify_three_stack.py [-v]

It starts its own server on a spare port (so it never disturbs a live run), writes four
fixture apps whose behaviour is known exactly, and asserts that `judge._collect_evidence`
reports that behaviour. Each fixture pins down one thing the audit found broken:

  three3d    the vendored r185 + importmap + arena-boot + arena-engine path actually works,
             loads a plain GLB *and* a Draco-compressed GLB, and renders (draw calls > 0)
  canvas2d   a non-Three.js app is measured on its own terms, not failed for having no scene
  mouseonly  keyboard does nothing, mouse does everything → keyboard_caused_change must be
             False while mouse_caused_change is True. The old keyboard-only probe reported
             one flat `input_caused_change=false` here, and the judge prompt turned that into
             an automatic FAIL for every criterion. 19% of this benchmark is mouse-driven.
  domerror   an app that catches its own exception and paints it into a full-screen overlay.
             `pageerror` never fires, so the old evidence said "no errors" about a page
             showing nothing but an error. dom_diag must catch it.
  promptskel the HTML skeleton *as written in a real suite.json*, byte for byte, with game code
             pasted where the prompt says to paste it. The skeleton is the contract we hand every
             model, so it has to boot — if scripts/retarget_three.py ever writes a skeleton that
             does not, every model fails the suite for our reason rather than theirs.

Exit code 0 = all fixtures behaved as specified.
"""

import argparse
import asyncio
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

THREE_VERSION = "185"

IMPORTMAP = """<script type="importmap">
{"imports": {"three": "/assets/_shared/three/build/three.module.min.js",
             "three/addons/": "/assets/_shared/three/jsm/"}}
</script>"""

# A plain GLB and a Draco-compressed one, so both loader paths are exercised.
PLAIN_GLB = "/assets/_shared/assets/cesium_man.glb"
DRACO_GLB = "/assets/gta5_city/assets/ferrari.glb"

FIXTURE_3D = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>*{margin:0}body{overflow:hidden}</style></head>
<body>
%(importmap)s
<script type="module">
import { THREE, Arena } from '/assets/_shared/arena-boot.js';

const game = new Arena.Game();
await game.init();

const state = { mode: 'play', frame: 0, game_time: 0, player_x: 0, player_z: 0,
                assets_loaded: 0, clicks: 0 };
window.__arena_state = state;

let loadError = null;
try {
  const assets = await game.assets.loadAll({ man: '%(plain)s', car: '%(draco)s' });
  for (const key of Object.keys(assets)) {
    assets[key].scene.position.x = state.assets_loaded * 3;
    game.scene.add(assets[key].scene);
    state.assets_loaded++;
  }
} catch (e) { loadError = String(e); }
window.__selftest = { three: THREE.REVISION, loadError };

game.scene.add(new THREE.Mesh(new THREE.BoxGeometry(2, 2, 2),
                              new THREE.MeshStandardMaterial({ color: 0xff5522 })));
addEventListener('click', () => { state.clicks++; });

const clock = new THREE.Clock();
(function tick() {
  requestAnimationFrame(tick);
  state.frame++;
  state.game_time = +clock.getElapsedTime().toFixed(2);
  // Both keys ADD, so no key sequence can cancel out to a net-zero diff.
  if (game.input.isDown('KeyW')) state.player_x += 0.5;
  if (game.input.isDown('KeyS')) state.player_z += 0.5;
  game.camera.position.set(6 + Math.sin(state.frame / 60) * 2, 4, 10);
  game.camera.lookAt(0, 1, 0);
  game.renderer.render(game.scene, game.camera);
})();
</script>
</body></html>
""" % {"importmap": IMPORTMAP, "plain": PLAIN_GLB, "draco": DRACO_GLB}

FIXTURE_2D = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>*{margin:0}body{overflow:hidden;background:#111}</style></head>
<body><canvas id="c"></canvas>
<script>
const c = document.getElementById('c'), ctx = c.getContext('2d');
c.width = innerWidth; c.height = innerHeight;
const state = { mode: 'play', frame: 0, score: 0, player_x: 100, game_time: 0 };
window.__arena_state = state;
addEventListener('keydown', e => {
  if (e.code === 'KeyD' || e.code === 'ArrowRight') state.player_x += 12;
  if (e.code === 'KeyA' || e.code === 'ArrowLeft') state.player_x -= 12;
  if (e.code === 'Space') state.score += 5;
});
const t0 = performance.now();
(function tick() {
  requestAnimationFrame(tick);
  state.frame++;
  state.game_time = +((performance.now() - t0) / 1000).toFixed(2);
  ctx.fillStyle = '#111'; ctx.fillRect(0, 0, c.width, c.height);
  ctx.fillStyle = '#4caf50';
  ctx.fillRect(state.player_x, 200 + Math.sin(state.frame / 12) * 40, 40, 40);
  ctx.fillStyle = '#fff'; ctx.font = '16px monospace';
  ctx.fillText('score ' + state.score, 20, 30);
})();
</script>
</body></html>
"""

# Every state field here moves on mouse input only. Keyboard is deliberately ignored.
FIXTURE_MOUSE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>*{margin:0}body{overflow:hidden;background:#222}</style></head>
<body><canvas id="c"></canvas>
<script>
const c = document.getElementById('c'), ctx = c.getContext('2d');
c.width = innerWidth; c.height = innerHeight;
const state = { mode: 'aim', frame: 0, shots: 0, aim_x: 0, aim_y: 0, dragged: 0, zoom: 1 };
window.__arena_state = state;
c.addEventListener('mousedown', () => { state.shots++; });
c.addEventListener('mousemove', e => { state.aim_x = e.clientX; state.aim_y = e.clientY;
                                       if (e.buttons) state.dragged++; });
c.addEventListener('wheel', e => { state.zoom = +(state.zoom + (e.deltaY < 0 ? 0.1 : -0.1)).toFixed(2); });
(function tick() {
  requestAnimationFrame(tick);
  state.frame++;
  ctx.fillStyle = '#222'; ctx.fillRect(0, 0, c.width, c.height);
  ctx.strokeStyle = '#e91e63'; ctx.lineWidth = 2;
  ctx.beginPath(); ctx.arc(state.aim_x, state.aim_y, 18 * state.zoom, 0, 6.284); ctx.stroke();
  ctx.fillStyle = '#fff'; ctx.font = '14px monospace';
  ctx.fillText('shots ' + state.shots + '  drag ' + state.dragged, 20, 24);
})();
</script>
</body></html>
"""

# Throws, catches its own exception, and paints it over the whole viewport. `pageerror`
# never fires — the only way to see this is to read the DOM.
FIXTURE_DOM_ERROR = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>*{margin:0}
#err{position:fixed;inset:0;background:#111;color:#f66;font:14px monospace;padding:2rem;z-index:99}
</style></head>
<body>
<script>
try {
  window.__missing_engine.start();
} catch (e) {
  const d = document.createElement('div');
  d.id = 'err';
  d.textContent = 'Failed to initialize scene: ' + e.message + ' — the game could not start.';
  document.body.appendChild(d);
}
</script>
</body></html>
"""

FIXTURES = {
    "three3d": FIXTURE_3D,
    "canvas2d": FIXTURE_2D,
    "mouseonly": FIXTURE_MOUSE,
    "domerror": FIXTURE_DOM_ERROR,
    "promptskel": None,      # built from a suite.json at run time by _prompt_skeleton()
}

# The suite whose skeleton is tested, and the placeholder line the prompt tells models to replace.
SKEL_SUITE = "gta5_city"
SKEL_PLACEHOLDER = "// YOUR GAME CODE HERE (complete working implementation)"

# Pasted verbatim where the placeholder was. Deliberately uses the *imported* THREE (not
# window.THREE) for the loaders, because those are two different objects inside arena-boot and
# only one of them carries GLTFLoader.
SKEL_GAME_CODE = """const game = new Arena.Game();
await game.init();
const state = { mode: 'play', frame: 0, player_x: 0,
                three_rev: THREE.REVISION,
                gltf_on_three: !!THREE.GLTFLoader,
                draco_on_three: !!THREE.DRACOLoader,
                orbit_on_three: !!THREE.OrbitControls,
                globals_match: window.THREE === THREE,
                arena_ready: !!(window.Arena && game.scene && game.renderer) };
window.__arena_state = state;
game.scene.add(new THREE.Mesh(new THREE.BoxGeometry(2, 2, 2),
                              new THREE.MeshStandardMaterial({ color: 0x2277ff })));
(function tick() {
  requestAnimationFrame(tick);
  state.frame++;
  if (game.input.isDown('KeyW')) state.player_x += 0.5;
  game.camera.position.set(5, 4, 8);
  game.camera.lookAt(0, 0, 0);
  game.renderer.render(game.scene, game.camera);
})();"""


def _prompt_skeleton() -> str:
    """Pull the ```html skeleton straight out of a suite prompt and make it runnable."""
    suite = json.loads((ROOT / "benchmarks" / SKEL_SUITE / "suite.json").read_text())
    text = suite["prompts"][0]["text"]
    m = re.search(r"```html\n(.*?)```", text, re.S)
    if not m:
        raise SystemExit(f"{SKEL_SUITE}: no ```html block in the prompt — nothing to verify")
    html = m.group(1)
    if SKEL_PLACEHOLDER not in html:
        raise SystemExit(f"{SKEL_SUITE}: skeleton no longer contains {SKEL_PLACEHOLDER!r}:\n{html}")
    return html.replace(SKEL_PLACEHOLDER, SKEL_GAME_CODE)


def _checks(name: str, ev: dict) -> list[tuple[str, bool, str]]:
    """(label, ok, detail) for one fixture. Every check is a claim the audit needs to hold."""
    live = ev.get("liveness") or {}
    inp = ev.get("input") or {}
    kb = inp.get("keyboard") or {}
    ms = inp.get("mouse") or {}
    sa = inp.get("self_advancing") or {}
    out: list[tuple[str, bool, str]] = []

    def chk(label, ok, detail=""):
        out.append((label, bool(ok), str(detail)))

    if name == "three3d":
        chk("detected as 3d_threejs", ev.get("game_type") == "3d_threejs", ev.get("game_type"))
        chk(f"three r{THREE_VERSION} loaded", ev.get("three_version") == THREE_VERSION, ev.get("three_version"))
        chk("importmap seen", (ev.get("loader_diag") or {}).get("uses_importmap"), "")
        chk("GLTFLoader on THREE", (ev.get("loader_diag") or {}).get("has_gltf_loader"), "")
        chk("DRACOLoader on THREE", (ev.get("loader_diag") or {}).get("has_draco_loader"), "")
        chk("both GLBs fetched ok", ev.get("assets_loaded", 0) >= 2 and ev.get("assets_failed", 1) == 0,
            f"loaded={ev.get('assets_loaded')} failed={ev.get('assets_failed')}")
        chk("GLBs added to scene", (ev.get("state_final") or {}).get("assets_loaded") == 2,
            (ev.get("state_final") or {}).get("assets_loaded"))
        chk("scene has meshes", len(ev.get("meshes") or []) > 0, len(ev.get("meshes") or []))
        chk("exposes scene/camera/renderer",
            ev.get("exposes_scene") and ev.get("exposes_camera") and ev.get("exposes_renderer"), "")
        chk("WebGL draw calls > 0", (live.get("draw_calls_delta") or 0) > 0, live.get("draw_calls_delta"))
        chk("rAF frames > 0", (live.get("frames_delta") or 0) > 0, live.get("frames_delta"))
        chk("liveness verdict is rendering", str(live.get("verdict", "")).startswith("rendering"), live.get("verdict"))
        # Software WebGL pins any GLB scene under 10 FPS, so an unaccelerated host makes every
        # performance criterion a measurement of the judge machine.
        chk("host GL is hardware-accelerated", live.get("fps_measurable") is True,
            f"{(ev.get('host_gl') or {}).get('renderer')} fps={live.get('fps_estimate')}")
        chk("frame rate is plausibly interactive", (live.get("fps_estimate") or 0) >= 20,
            f"fps={live.get('fps_estimate')} on {(ev.get('host_gl') or {}).get('renderer')}")
        chk("input dispatch not stalled by the renderer",
            (kb.get("window_ms") or 0) < 12000 and (ms.get("window_ms") or 0) < 12000,
            f"keyboard={kb.get('window_ms')}ms mouse={ms.get('window_ms')}ms (ideal ~4800 / ~1700)")
        chk("keyboard moved state", ev.get("keyboard_caused_change") is True, kb.get("state_diff"))
        chk("frame/clock discounted, not credited to input",
            "frame" in (sa.get("keys") or []) and "frame" not in (kb.get("state_diff") or {}),
            f"self_advancing={sa.get('keys')} kb_attributed={sorted((kb.get('state_diff') or {}).keys())}")
        chk("mouse moved state", ev.get("mouse_caused_change") is True, ms.get("state_diff"))
        chk("no page errors", not [e for e in ev.get("console_errors", []) if "pageerror" in e],
            [e for e in ev.get("console_errors", []) if "pageerror" in e][:2])
        chk("no DOM error text", not (ev.get("dom_diag") or {}).get("error_lines"),
            ((ev.get("dom_diag") or {}).get("error_lines") or [])[:1])

    elif name == "canvas2d":
        chk("detected as 2d_canvas", ev.get("game_type") == "2d_canvas", ev.get("game_type"))
        chk("no three version reported", ev.get("three_version") in (None, ""), ev.get("three_version"))
        chk("keyboard moved state", ev.get("keyboard_caused_change") is True, kb.get("state_diff"))
        chk("mouse changed NOTHING (nothing listens)", ev.get("mouse_caused_change") is False,
            ms.get("state_diff"))
        chk("rAF frames > 0", (live.get("frames_delta") or 0) > 0, live.get("frames_delta"))
        # judge.py's draw-call probe deliberately counts Canvas 2D raster calls too (so animating
        # 2D pages don't read as dead). This fixture animates, so the merged counter must be > 0 —
        # the old "zero WebGL draw calls" expectation predates that instrumentation (stale check,
        # repurposed 2026-07-31 to assert the 2D liveness channel actually counts).
        chk("2D raster calls counted (canvas2d liveness)", (live.get("draw_calls_delta") or 0) > 0,
            live.get("draw_calls_delta"))
        chk("pixels change between frames", live.get("pixels_changed_between_frames") is True,
            live.get("pixel_change_pct"))
        chk("not judged frozen", live.get("verdict") != "frozen", live.get("verdict"))

    elif name == "mouseonly":
        final = ev.get("state_final") or ev.get("state_after_input") or {}
        chk("keyboard changed NOTHING", ev.get("keyboard_caused_change") is False,
            f"attributed={kb.get('state_diff')} raw={sorted((kb.get('state_diff_unattributed') or {}).keys())}")
        chk("self-advancing keys were detected", bool(sa.get("keys")), sa.get("keys"))
        chk("mouse changed state", ev.get("mouse_caused_change") is True,
            sorted((ms.get("state_diff") or {}).keys()))
        chk("mouse ops all ran", len(ms.get("ops") or []) >= 6, ms.get("ops"))
        chk("click landed on canvas", (ev.get("mouse_target") or {}).get("on_canvas") is True,
            ev.get("mouse_target"))
        chk("click registered", (final.get("shots") or 0) > 0, final.get("shots"))
        chk("drag registered", (final.get("dragged") or 0) > 0, final.get("dragged"))
        chk("wheel registered", final.get("zoom") != 1, final.get("zoom"))
        # With a static idle window, pixel evidence is trustworthy — and it agrees with the state
        # diffs. This is the pair of signals the old single-flag evidence could not distinguish.
        chk("pixel evidence agrees (idle static, mouse moved pixels)",
            sa.get("pixels_changed") is False and ms.get("pixels_changed") is True
            and kb.get("pixels_changed") is False,
            f"kb={kb.get('pixels_changed')} idle={sa.get('pixels_changed')} mouse={ms.get('pixels_changed')}")
        chk("legacy input_caused_change still true", ev.get("input_caused_change") is True, "")

    elif name == "domerror":
        dd = ev.get("dom_diag") or {}
        chk("DOM error text found", bool(dd.get("error_lines")), (dd.get("error_lines") or [])[:1])
        chk("blocking overlay found", bool(dd.get("blocking_overlay")),
            (dd.get("blocking_overlay") or {}).get("coverage_pct"))
        chk("pageerror stayed silent (that's the point)",
            not [e for e in ev.get("console_errors", []) if "pageerror" in e], "")
        chk("no render loop detected", (live.get("frames_delta") or 0) == 0, live.get("frames_delta"))

    elif name == "promptskel":
        final = ev.get("state_final") or {}
        chk("suite skeleton boots at all", ev.get("game_type") == "3d_threejs", ev.get("game_type"))
        chk(f"skeleton loads r{THREE_VERSION}", str(final.get("three_rev")) == THREE_VERSION,
            f"state.three_rev={final.get('three_rev')} evidence={ev.get('three_version')}")
        chk("engine is ready after the boot import", final.get("arena_ready") is True, final)
        # arena-boot exports one object and publishes another; if they diverge, module code sees a
        # THREE without the loaders while the classic-script engine sees one with them.
        chk("imported THREE is window.THREE", final.get("globals_match") is True,
            final.get("globals_match"))
        chk("GLTFLoader/DRACOLoader/OrbitControls on the imported THREE",
            all(final.get(k) is True for k in ("gltf_on_three", "draco_on_three", "orbit_on_three")),
            {k: final.get(k) for k in ("gltf_on_three", "draco_on_three", "orbit_on_three")})
        chk("no page errors from the skeleton",
            not [e for e in ev.get("console_errors", []) if "pageerror" in e],
            [e for e in ev.get("console_errors", []) if "pageerror" in e][:2])
        chk("renders", (live.get("draw_calls_delta") or 0) > 0, live.get("draw_calls_delta"))
        chk("keyboard reaches module-scoped code", ev.get("keyboard_caused_change") is True,
            kb.get("state_diff"))

    return out


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true", help="dump the full evidence dict")
    ap.add_argument("--only", help="run one fixture by name")
    args = ap.parse_args()

    from app.config import settings
    from app.services.deprecated.judge import _collect_evidence
    from app.services.scoring import JudgeUnmeasurable

    names = [args.only] if args.only else list(FIXTURES)
    root = settings.sandbox_dir / "_selftest"
    shots = root / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    for name in names:
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(FIXTURES[name] or _prompt_skeleton())

    port = _free_port()
    print(f"starting server on 127.0.0.1:{port} …")
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "uvicorn"), "app.main:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        import urllib.request
        for _ in range(80):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/suites", timeout=1).read()
                break
            except Exception:
                if proc.poll() is not None:
                    print("server died:\n" + (proc.stderr.read().decode()[-2000:] if proc.stderr else ""))
                    return 1
                time.sleep(0.25)
        else:
            print("server never came up")
            return 1

        failures = 0
        for name in names:
            url = f"http://127.0.0.1:{port}/sandbox/_selftest/{name}/index.html"
            print(f"\n── {name} ──\n   {url}")
            t0 = time.time()
            try:
                ev = await _collect_evidence(url, shots, f"selftest_{name}")
            except JudgeUnmeasurable as exc:
                print(f"   UNMEASURABLE [{exc.kind}] {exc.detail[:200]}")
                failures += 1
                continue
            (root / f"{name}_evidence.json").write_text(json.dumps(ev, indent=2, default=str))
            if args.verbose:
                print(json.dumps(ev, indent=2, default=str)[:6000])
            for label, ok, detail in _checks(name, ev):
                mark = "PASS" if ok else "FAIL"
                if not ok:
                    failures += 1
                print(f"   [{mark}] {label}" + (f"  ({detail})" if detail and not ok else ""))
            print(f"   evidence → {root / (name + '_evidence.json')}  ({time.time()-t0:.0f}s)")

        print(f"\n{'ALL CHECKS PASSED' if not failures else str(failures) + ' CHECK(S) FAILED'}")
        return 1 if failures else 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
