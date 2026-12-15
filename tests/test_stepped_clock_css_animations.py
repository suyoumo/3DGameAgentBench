"""CSS animations / transitions / element.animate() follow the virtual stepped clock.

Without the pinning, these run on wall-clock time: fast stepping covers seconds of game time in
milliseconds of wall time, so a CSS fade-out toast stays at full opacity long after the game's own
clock says it is gone (a T115 practice toast was still opaque 360 virtual frames later).
"""
from __future__ import annotations

import time

import pytest

from app.services.lean_assertion import STEPPED_CLOCK_JS

sync_api = pytest.importorskip("playwright.sync_api")

PAGE = """<!doctype html><html><head><style>
#toast { opacity: 0; }
#toast.show { animation: fadeOut 2.4s linear forwards; }
@keyframes fadeOut { from { opacity: 1 } to { opacity: 0 } }
#veil { opacity: 0; transition: opacity 0.5s linear; }
#veil.on { opacity: 1; }
#spin { animation: pulse 1s linear infinite; }
@keyframes pulse { from { opacity: 0 } to { opacity: 1 } }
</style></head><body>
<div id="toast">OUT OF BOUNDS</div><div id="veil">PAUSED</div><div id="spin">*</div><div id="box">box</div>
<script>
window.__ends = [];
document.getElementById('toast').addEventListener('animationend', () => window.__ends.push('toast'));
document.getElementById('veil').addEventListener('transitionend', () => window.__ends.push('veil'));
function loop() { requestAnimationFrame(loop); }
requestAnimationFrame(loop);
</script></body></html>"""

OPACITY = "id => +getComputedStyle(document.getElementById(id)).opacity"


def _wait_event(page, name, timeout=2.0):
    # page.wait_for_function polls on requestAnimationFrame, which the stepped clock virtualises.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if page.evaluate(f"window.__ends.includes({name!r})"):
            return
        time.sleep(0.05)
    raise AssertionError(f"{name} end event never fired: {page.evaluate('window.__ends')}")


@pytest.fixture(scope="module")
def page():
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # pragma: no cover - browser not installed
            pytest.skip(f"chromium unavailable: {exc}")
        context = browser.new_context()
        context.add_init_script(STEPPED_CLOCK_JS)
        pg = context.new_page()
        yield pg
        browser.close()


def _fresh(page):
    page.set_content(PAGE)
    page.evaluate("window.__step(2)")


def test_css_animation_follows_virtual_time_not_wall_time(page):
    _fresh(page)
    page.evaluate("document.getElementById('toast').classList.add('show')")
    page.evaluate("window.__step(1)")
    start = page.evaluate(OPACITY, "toast")
    time.sleep(0.6)                                   # wall time alone must not advance the fade
    assert abs(page.evaluate(OPACITY, "toast") - start) < 0.02
    page.evaluate("window.__step(72)")                # +1.2 s virtual of a 2.4 s linear fade
    assert 0.4 < page.evaluate(OPACITY, "toast") < 0.6
    page.evaluate("window.__step(90)")                # past the 2.4 s end
    assert page.evaluate(OPACITY, "toast") == 0
    _wait_event(page, "toast")


def test_t115_toast_is_gone_360_frames_later(page):
    _fresh(page)
    page.evaluate("document.getElementById('toast').classList.add('show')")
    page.evaluate("window.__step(360)")
    assert page.evaluate(OPACITY, "toast") == 0


def test_css_transition_follows_virtual_time(page):
    _fresh(page)
    page.evaluate("document.getElementById('veil').classList.add('on')")
    page.evaluate("window.__step(15)")                # 0.25 s of a 0.5 s linear transition
    assert 0.35 < page.evaluate(OPACITY, "veil") < 0.65
    page.evaluate("window.__step(30)")
    assert page.evaluate(OPACITY, "veil") == 1
    _wait_event(page, "veil")


def test_infinite_animation_and_element_animate_follow_virtual_time(page):
    _fresh(page)
    page.evaluate("window.__step(30)")                # 0.5 s into a 1 s linear pulse cycle
    first = page.evaluate(OPACITY, "spin")
    page.evaluate("window.__step(60)")                # one full cycle later: same phase
    assert abs(page.evaluate(OPACITY, "spin") - first) < 0.05
    page.evaluate("""() => { window.__a = document.getElementById('box').animate(
        [{opacity: 1}, {opacity: 0}], {duration: 1000, fill: 'forwards'}); }""")
    page.evaluate("window.__step(30)")
    assert 0.4 < page.evaluate(OPACITY, "box") < 0.6


def test_page_paused_animation_stays_paused(page):
    _fresh(page)
    page.evaluate("""() => { window.__a = document.getElementById('box').animate(
        [{opacity: 1}, {opacity: 0}], {duration: 1000, fill: 'forwards'}); }""")
    page.evaluate("window.__step(30)")
    page.evaluate("window.__a.pause()")
    held = page.evaluate(OPACITY, "box")
    page.evaluate("window.__step(30)")
    assert abs(page.evaluate(OPACITY, "box") - held) < 0.02
    page.evaluate("window.__a.play()")
    page.evaluate("window.__step(15)")
    assert page.evaluate(OPACITY, "box") < held - 0.15
