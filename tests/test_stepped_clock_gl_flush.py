"""The stepped clock flushes every WebGL context once per virtual frame.

A real browser presents (and so flushes) after each rAF; __step(n) runs n frames in one JS task, and
without a flush ANGLE/Metal kept every frame's buffers alive until the GPU process ran out of memory
(T069: 166 MB -> 3.8 GB in ~6 s, then "GPU process exited unexpectedly", the game's context was lost,
and after three crashes Chromium blocked WebGL for the whole pool).
"""
from __future__ import annotations

import pytest

from app.config import browser_launch_args
from app.services.lean_assertion import STEPPED_CLOCK_JS

sync_api = pytest.importorskip("playwright.sync_api")

PAGE = """<!doctype html><html><body>
<canvas id="a" width="32" height="32"></canvas><canvas id="b" width="32" height="32"></canvas>
<canvas id="d" width="8" height="8"></canvas>
<script>
const ca = document.getElementById('a');
window.__gl = ca.getContext('webgl');
window.__gl2 = document.getElementById('b').getContext('webgl2');
window.__same = window.__gl === ca.getContext('webgl');
window.__ctx2d = document.getElementById('d').getContext('2d');
window.__frames = 0;
function loop() {
  window.__frames++;
  for (const g of [window.__gl, window.__gl2]) {
    if (!g || g.isContextLost()) continue;
    g.clearColor(0, 0.5, 0, 1); g.clear(g.COLOR_BUFFER_BIT);
  }
  window.__ctx2d.fillRect(0, 0, 8, 8);
  requestAnimationFrame(loop);
}
requestAnimationFrame(loop);
</script></body></html>"""


@pytest.fixture(scope="module")
def page():
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=browser_launch_args())
        except Exception as exc:  # pragma: no cover - browser not installed
            pytest.skip(f"chromium unavailable: {exc}")
        context = browser.new_context()
        context.add_init_script(STEPPED_CLOCK_JS)
        pg = context.new_page()
        pg.set_content(PAGE)
        if not pg.evaluate("!!window.__gl && !!window.__gl2"):
            browser.close()
            pytest.skip("WebGL unavailable in this headless Chromium")
        yield pg
        browser.close()


def test_each_webgl_context_is_flushed_once_per_virtual_frame(page):
    page.evaluate("window.__step(2)")
    f0, n0 = page.evaluate("[window.__det.gl_flushes, window.__frames]")
    page.evaluate("window.__step(30)")
    f1, n1 = page.evaluate("[window.__det.gl_flushes, window.__frames]")
    assert n1 - n0 == 30
    assert f1 - f0 == 60                  # two WebGL contexts, one flush each per frame; the 2d canvas is not touched


def test_get_context_keeps_native_semantics(page):
    assert page.evaluate("window.__same") is True
    assert page.evaluate("window.__gl instanceof WebGLRenderingContext") is True
    assert page.evaluate("window.__gl2 instanceof WebGL2RenderingContext") is True
    assert page.evaluate("window.__ctx2d instanceof CanvasRenderingContext2D") is True
    assert page.evaluate("document.createElement('canvas').getContext('bogus')") is None


def test_flush_leaves_rendering_unchanged(page):
    page.evaluate("window.__step(3)")
    px = page.evaluate(
        "() => { const g = window.__gl; const p = new Uint8Array(4);"
        " g.clearColor(0, 0.5, 0, 1); g.clear(g.COLOR_BUFFER_BIT); g.readPixels(0, 0, 1, 1, g.RGBA, g.UNSIGNED_BYTE, p);"
        " return Array.from(p); }"
    )
    assert px[0] == 0 and 126 <= px[1] <= 129 and px[2] == 0 and px[3] == 255


def test_lost_context_is_skipped(page):
    page.evaluate("window.__gl2.getExtension('WEBGL_lose_context').loseContext()")
    page.evaluate("window.__step(1)")
    f0 = page.evaluate("window.__det.gl_flushes")
    out = page.evaluate("window.__step(10)")
    assert out == []
    assert page.evaluate("window.__det.gl_flushes") - f0 == 10     # only the live webgl context
