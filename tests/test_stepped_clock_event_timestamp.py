"""Event.timeStamp follows the virtual stepped clock.

Event.timeStamp is wall-clock time. T110 resets everything when R is held for 1 s, measured as
keyup.timeStamp - keydown.timeStamp. Under 4 concurrent scenarios a 10-frame tap took more than 1 s
of wall time, so the game read it as a long press and dropped back to the title screen. Each event
now reports the virtual time of its first read, i.e. the virtual time at which it was dispatched.
"""
from __future__ import annotations

import time

import pytest

from app.services.lean_assertion import STEPPED_CLOCK_JS

sync_api = pytest.importorskip("playwright.sync_api")

PAGE = """<!doctype html><html><body><div id="hud">study 3</div><script>
(function () {   // set_content reuses the window: no top-level let/const
window.__ts = {};
window.__screen = 'study3';
let downAt = null;
window.addEventListener('keydown', (e) => { if (e.code === 'KeyR' && !e.repeat) { downAt = e.timeStamp; window.__ts.down = e.timeStamp; } });
window.addEventListener('keyup', (e) => {
  if (e.code !== 'KeyR' || downAt === null) return;
  window.__ts.up = e.timeStamp;
  window.__ts.again = e.timeStamp;            // a second read of the same event
  window.__screen = (e.timeStamp - downAt) >= 1000 ? 'title' : 'study3';   // hold 1 s = full reset
  downAt = null;
});
function loop() { requestAnimationFrame(loop); }
requestAnimationFrame(loop);
})();
</script></body></html>"""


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


def test_slow_host_between_keydown_and_keyup_is_not_a_long_press(page):
    _fresh(page)
    page.keyboard.down("KeyR")
    time.sleep(1.2)                                   # host slowness: wall time only, no virtual frames
    page.keyboard.up("KeyR")
    ts = page.evaluate("window.__ts")
    assert ts["up"] - ts["down"] < 50, ts             # wall-clock timeStamp would give ~1200
    assert page.evaluate("window.__screen") == "study3"


def test_hold_length_follows_virtual_frames(page):
    _fresh(page)
    page.keyboard.down("KeyR")
    page.evaluate("window.__step(66)")                # 66 virtual frames = 1.1 s
    page.keyboard.up("KeyR")
    ts = page.evaluate("window.__ts")
    assert 1090 < ts["up"] - ts["down"] < 1110, ts
    assert page.evaluate("window.__screen") == "title"


def test_an_event_keeps_the_time_of_its_first_read(page):
    _fresh(page)
    page.keyboard.down("KeyR")
    page.evaluate("window.__step(5)")
    page.keyboard.up("KeyR")
    ts = page.evaluate("window.__ts")
    assert ts["again"] == ts["up"]
    assert page.evaluate("window.__det.event_timestamp_reads") > 0
    assert page.evaluate("window.__det.errors") == []
