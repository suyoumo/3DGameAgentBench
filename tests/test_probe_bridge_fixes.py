"""Stage 1 probe health: closure bridge inside wrapper functions, probe liveness, step_until errors."""
from pathlib import Path

from app.services.lean_assertion import cartographer
from app.services.lean_assertion.agent_loop import _inject_closure_bridge_html, _js_match_brace

BRIDGE = ";try{window.__eval_bridge=function(__c){return eval(__c);};}catch(__e){}"
INNER = (
    ";try{window.__eval_bridge=function(__c){try{return eval(__c);}catch(__e){"
    "if(__e instanceof ReferenceError&&/before initialization/.test(String(__e.message)))return (0,eval)(__c);"
    "throw __e;}};}catch(__e){}"
)
FALLBACK = ";try{if(typeof window.__eval_bridge!=='function')window.__eval_bridge=function(__c){return eval(__c);};}catch(__e){}"
FILLER = "\n".join(
    "  const v" + str(i) + " = {a: '{', b: `x${" + ("v" + str(i - 1) if i else "0") + "}`, c: /[{}]/g};" for i in range(60)
)


def _page(script: str) -> str:
    return f"<html><body><script src='three.min.js'></script><script>{script}</script></body></html>"


def test_bridge_goes_inside_a_wrapper_called_with_arguments():
    script = (
        "\n'use strict';\nfunction launch(T){\n  'use strict';\n  let phase = 'ready';\n" + FILLER +
        "\n  requestAnimationFrame(function frame(){ requestAnimationFrame(frame); });\n}\n"
        "if(window.THREE)launch(window.THREE);else import('./three.module.js').then(launch);\n"
    )
    out, _ = _inject_closure_bridge_html(_page(script))
    body_start = out.index("function launch(T){")
    inner = out.index(INNER)
    assert body_start < inner < out.index("let phase")
    # the directive prologue stays first in the function body
    assert out.index("'use strict';", body_start) < inner
    assert FALLBACK in out and out.index(FALLBACK) > out.index("then(launch)")


def test_bridge_goes_inside_async_boot_and_assigned_function():
    for head, call in (
        ("async function boot(){", "\nboot().catch(err=>{console.error(err);document.title='x'});\n"),
        ("window.startAlpine = function(THREE) {", ";\n"),
    ):
        script = f"\n{head}\n  let mode = 'ready';\n{FILLER}\n}}{call}"
        out, _ = _inject_closure_bridge_html(_page(script))
        assert out.index(head) < out.index(INNER) < out.index("let mode"), head


def test_top_level_scripts_and_iifes_keep_the_old_placement():
    helper_first = "\nfunction clamp(a,b,c){return Math.max(b,Math.min(c,a));}\nlet phase='ready';\n" + FILLER + "\nrequestAnimationFrame(loop);\n"
    out, _ = _inject_closure_bridge_html(_page(helper_first))
    assert FALLBACK not in out and out.index(BRIDGE) > out.index("requestAnimationFrame(loop)")
    iife = "\n(function(){\n  let phase='ready';\n" + FILLER + "\n})();\n"
    out, _ = _inject_closure_bridge_html(_page(iife))
    assert FALLBACK not in out and out.index("let phase") < out.index(BRIDGE) < out.index("})();")


def test_brace_matcher_skips_strings_templates_comments_and_regexes():
    src = "{ const a = '}'; const b = \"{\"; const c = `${ {x: 1}.x } }`; // }\n /* } */ const d = /[}]/g; if (a) { return 1 / 2; } }"
    assert _js_match_brace(src, 0) == len(src) - 1
    assert _js_match_brace("{ const s = '} ", 0) is None


def test_probe_liveness_counts_fields_with_data():
    dead = {"phase": None, "score": {}, "trains": [], "player": {"x": None}, "audio_len": 0}
    assert cartographer._probe_liveness(dead) == (0, 4)
    live = {"phase": "playing", "score": 0, "trains": [{"id": None}], "player": {"x": 1.5}, "audio_len": 3}
    assert cartographer._probe_liveness(live) == (3, 4)
    assert cartographer._probe_liveness(None) == (0, 0)


def test_step_until_expression_error_reaches_traj_repair():
    pack = {"events": [{"op": "step_until", "label": "wait_night2", "reached": False, "stalled": True,
                        "expr": "S.__probe.player.z > 3", "expr_error": "TypeError: Cannot read properties of null (reading 'z')"}]}
    misses = cartographer._scenario_missed_goals(pack)
    assert len(misses) == 1 and "stalled" in misses[0] and "expr_error=TypeError" in misses[0]


def test_inner_bridge_survives_a_binding_in_its_temporal_dead_zone(tmp_path):
    """An async wrapper suspended at an await before `let yaw` (T069): `typeof yaw` inside the closure throws a
    TDZ ReferenceError; the bridge must fall back to a global-scope evaluation instead of losing the probe."""
    import shutil, subprocess
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node not installed")
    script = (
        "\nasync function loadDistrict(){\n  const A = 1;\n" + FILLER +
        "\n  await new Promise(()=>{});\n  let yaw = 0;\n}\nloadDistrict().catch(()=>{});\n"
    )
    out, _ = _inject_closure_bridge_html(_page(script))
    assert out.index("async function loadDistrict(){") < out.index(INNER) < out.index("let yaw")
    js = out.split("<script>", 1)[1].split("</script>", 1)[0]
    probe = "({a: typeof A !== 'undefined' ? A : null, yaw: typeof yaw !== 'undefined' ? yaw : null, st: (globalThis.__arena_state||{}).phase || null})"
    harness = (
        "globalThis.window = globalThis; globalThis.__arena_state = {phase: 'loading'};\n" + js +
        "\nconsole.log(JSON.stringify(window.__eval_bridge(" + repr(probe) + ")));"
        "\ntry { window.__eval_bridge('yaw + 1'); console.log('no-throw'); } catch (e) { console.log(e.name); }"
    )
    f = tmp_path / "t.js"
    f.write_text(harness)
    res = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=30)
    lines = res.stdout.strip().splitlines()
    assert lines[0] == '{"a":null,"yaw":null,"st":"loading"}', res.stdout + res.stderr
    # a direct (non-typeof) read still reports an error rather than inventing a value
    assert lines[1] == "ReferenceError"


def test_step_until_and_steer_fill_probe_only_fields_into_S(tmp_path):
    """opus T021: __arena_state carries only phase/autopilot; rally/setNo/score live in the probe. Planners wrote
    `S.setNo === 3`, which read undefined for 18000 frames. Both evaluators must fill S's absent/null top-level keys
    from S.__probe while S's own values win."""
    import re, shutil, subprocess
    src = Path(cartographer.__file__).read_text()
    fills = re.findall(r"if \(S\.__probe && typeof S\.__probe === 'object' && !Array\.isArray\(S\.__probe\)\) \{\n\s*(for \(const k of Object\.keys\(S\.__probe\)\).*?)\n", src)
    assert len(fills) == 2, "fill must sit in both the step_until and the steer evaluator"
    assert src.index(fills[0]) < src.index("let hit = false;")
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node not installed")
    js = (
        "const fill = (S) => { if (S.__probe && typeof S.__probe === 'object' && !Array.isArray(S.__probe)) { " + fills[0] + " } return S; };\n"
        "const S = fill({phase: 'playing', autopilot: true, setNo: null, __probe: {phase: 'menu', rally: 'Rally', setNo: 3, score: {A: 2}}});\n"
        "console.log(JSON.stringify([S.phase, S.rally, S.setNo, S.score.A, S.__probe.rally, (S.phase === 'playing' && S.setNo === 3)]));\n"
        "console.log(JSON.stringify(Object.keys(fill({a: 1, __probe: []})).sort()));"
    )
    f = tmp_path / "fill.js"
    f.write_text(js)
    res = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=30)
    lines = res.stdout.strip().splitlines()
    assert lines[0] == '["playing","Rally",3,2,"Rally",true]', res.stdout + res.stderr
    assert lines[1] == '["__probe","a"]'


def _png_rgb(w, h, pixel):
    import struct, zlib
    raw = b"".join(b"\x00" + b"".join(bytes(pixel(x, y)) for x in range(w)) for y in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def test_replay_compare_pixel_diff_separates_render_noise_from_visible_change(tmp_path):
    """o55 T091: two replays with identical state produced byte-different PNGs (max channel delta 11), and the judge
    read shots_identical=false as "frames differ" -> FAIL. Pixel stats must call render noise equivalent and a real
    visual change not equivalent, and the judge summary must carry both with an explanation."""
    import asyncio
    from playwright.async_api import async_playwright
    from app.services.scene_harness import browser_launch_args

    base = lambda x, y: (x * 4 % 256, y * 4 % 256, 90)
    noisy = lambda x, y: tuple(min(255, c + (9 if (x + y) % 3 == 0 else 0)) for c in base(x, y))
    edge = lambda x, y: (255, 255, 255) if (x, y) in {(1, 1), (5, 7)} else noisy(x, y)
    moved = lambda x, y: (250, 10, 10) if 10 <= x < 30 and 10 <= y < 30 else base(x, y)
    files = {}
    for name, fn in (("a", base), ("noise", noisy), ("edge", edge), ("moved", moved)):
        files[name] = tmp_path / f"{name}.png"
        files[name].write_bytes(_png_rgb(64, 48, fn))
    files["small"] = tmp_path / "small.png"
    files["small"].write_bytes(_png_rgb(32, 48, base))

    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            try:
                page = await (await browser.new_context()).new_page()
                pairs = [(files["a"], files[k]) for k in ("a", "noise", "edge", "moved", "small")]
                return await cartographer._replay_pixel_diffs(page, pairs)
            finally:
                await browser.close()

    same, noise, edge, moved, small = asyncio.run(run())
    assert same["diff_px"] == 0 and same["max_delta"] == 0
    assert noise["diff_px"] > 900 and noise["max_delta"] == 9 and noise["over_tol_px"] == 0
    assert edge["over_tol_px"] == 2
    assert moved["over_tol_px"] == 400 and moved["max_delta"] > 200
    assert small["size_mismatch"] == [[64, 48], [32, 48]]
    assert cartographer._render_equivalent([same, noise, edge], 3) is True
    assert cartographer._render_equivalent([same, moved], 2) is False
    assert cartographer._render_equivalent([same, small], 2) is False
    assert cartographer._render_equivalent([same], 2) is None
    assert cartographer._render_equivalent([same, {"shot": "x", "error": "boom"}], 2) is None

    ev = {"frame": 10, "op": "replay_compare", "label": "det", "steps_count": 3, "identical": True, "shots_compared": True,
          "shots_identical": False, "shots_render_equivalent": True, "shot_pixel_diff": [same, noise], "shots_count": [2, 2],
          "diff": {}, "run_a_final": {}, "run_b_final": {}}
    text = cartographer.format_scenario_timeline_for_judge({"events": [ev], "shots": [], "errors": []})
    assert '"shots_render_equivalent": true' in text and "GPU rasterization noise" in text
    assert '"max_delta": 9' in text and '"max_delta": 0' not in text  # only differing frames are listed


def test_blur_focus_is_a_real_focus_switch_without_leaking_released_input(tmp_path):
    """Codex judges left focus-switch atoms UNKNOWN because the harness blur was a bare synthetic event (isTrusted=false)
    and specs ask for a real switch ("可信 blur"). blur_focus must make this page's window really lose and regain focus
    (trusted blur/focus), hide the page for a tab switch, deliver no keyup/mouseup for input released while away, and
    leave Playwright's key state clean so a later press is a fresh keydown (it used to arrive as repeat=true)."""
    import asyncio
    from playwright.async_api import async_playwright
    from app.services.scene_harness import browser_launch_args

    log_js = """window.__log = []; window.__step = (n) => { __log.push(['step', n]); };
      for (const t of ['blur', 'focus']) window.addEventListener(t, e => __log.push([t, e.isTrusted, document.hidden, document.hasFocus()]));
      document.addEventListener('visibilitychange', e => __log.push(['vis', e.isTrusted, document.visibilityState]));
      window.addEventListener('keydown', e => __log.push(['keydown', e.code, e.repeat]));
      for (const t of ['keyup', 'mousedown', 'mouseup', 'click']) window.addEventListener(t, e => __log.push([t, e.code || e.button]));"""

    async def one(browser, mode, hold_mouse):
        ctx = await browser.new_context()
        page = await ctx.new_page()
        await page.set_content(f"<script>{log_js}</script><body style='height:600px'>x</body>")
        await page.keyboard.down("KeyW")
        if hold_mouse:
            await page.mouse.move(100, 100)
            await page.mouse.down()
        rec = await cartographer._focus_switch(page, mode, ["KeyW"], 20)
        await page.keyboard.down("KeyW")
        await page.keyboard.up("KeyW")
        if hold_mouse:
            await page.mouse.down()
            await page.mouse.up()
        log = await page.evaluate("window.__log")
        await ctx.close()
        return rec, log

    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            try:  # two switches at once in one browser, as concurrent scenarios do
                return await asyncio.gather(one(browser, "tab", True), one(browser, "window", False))
            finally:
                await browser.close()

    (tab_rec, tab_log), (win_rec, win_log) = asyncio.run(run())
    assert tab_rec["trusted_blur"] and tab_rec["trusted_focus"], tab_rec
    assert tab_rec["away_state"] == {"hidden": True, "visibilityState": "hidden", "hasFocus": False}
    assert tab_log == [["keydown", "KeyW", False], ["mousedown", 0], ["blur", True, False, False], ["vis", False, "hidden"], ["step", 20],
                       ["vis", False, "visible"], ["focus", True, False, True], ["keydown", "KeyW", False], ["keyup", "KeyW"],
                       ["mousedown", 0], ["mouseup", 0], ["click", 0]]
    assert win_rec["trusted_blur"] and win_rec["trusted_focus"] and win_rec["away_state"]["hidden"] is False
    assert win_log == [["keydown", "KeyW", False], ["blur", True, False, False], ["step", 20], ["focus", True, False, True],
                       ["keydown", "KeyW", False], ["keyup", "KeyW"]]

    ev = {"frame": 90, "op": "blur_focus", "label": "switch_while_w_held", "frames": 20, "mode": "tab", "held_before_blur": ["KeyW"],
          "keyup_suppressed": True, "trusted_blur": True, "trusted_focus": True, "away_state": tab_rec["away_state"]}
    text = cartographer.format_scenario_timeline_for_judge({"events": [ev, dict(ev, mode="window", frame=200, trusted_blur=False)], "shots": [], "errors": []})
    assert "[f=90 FOCUS_SWITCH]" in text and "another browser tab" in text and "trusted window blur" in text
    assert "another app window" in text and "synthetic window blur" in text and "no keyup/mouseup reached this page" in text
