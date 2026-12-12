"""The smoke check names the game's own window objects when the probe reads null and __arena_state is absent.

gpt6astra T009 keeps all code inside `function boot(THREE){...}` and publishes `window.stadium` (getters for state,
players, ball, score, time). The probe read closure names that do not exist globally, every field was null, the
smoke check passed it because there was no __arena_state to point at, and the whole task went UNKNOWN.
"""
from __future__ import annotations

import pytest

from app.services.lean_assertion.cartographer import _APP_GLOBALS_JS

sync_api = pytest.importorskip("playwright.sync_api")

PAGE = """<!doctype html><html><body><script>
window.__step = n => n; window.__eval_bridge = c => c; window.__arena_audio_log = [];
window.THREE = {Scene: 1, Mesh: 2, Vector3: 3, REVISION: '185'};
window.helper = {a: 1};
var hits = 0;
(function boot(){
  let state = 'playing', score = [1, 0], players = [{x: 0}];
  window.stadium = {get state(){ hits++; return state; }, get score(){ hits++; return score; },
                    get players(){ hits++; return players; }, get time(){ hits++; return 12; }};
})();
</script></body></html>"""


@pytest.fixture(scope="module")
def page():
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        pg = browser.new_page()
        pg.set_content(PAGE)
        yield pg
        browser.close()


def test_lists_game_object_with_getter_names(page):
    out = page.evaluate(_APP_GLOBALS_JS)
    assert out == [{"name": "stadium", "keys": ["state", "score", "players", "time"]}]


def test_getters_are_not_invoked(page):
    page.evaluate(_APP_GLOBALS_JS)
    assert page.evaluate("hits") == 0


def test_harness_and_library_globals_and_small_objects_are_skipped(page):
    names = [g["name"] for g in page.evaluate(_APP_GLOBALS_JS)]
    for skipped in ("__step", "__eval_bridge", "__arena_audio_log", "THREE", "helper", "hits"):
        assert skipped not in names


def test_smoke_probe_js_parses_a_probe_larger_than_4000_chars(page):
    from app.services.lean_assertion.cartographer import _SMOKE_PROBE_JS

    big = "(() => ({phase: 'playing', items: Array.from({length: 400}, (_, i) => ({id: i, x: i * 1.5}))}))()"
    ctx = page.context.browser.new_context()  # no stand-in __eval_bridge (set_content keeps the window)
    fresh = ctx.new_page()
    fresh.set_content("<body></body>")
    r = fresh.evaluate(_SMOKE_PROBE_JS, big)
    ctx.close()
    assert r["ok"] is True and len(r["value"]["items"]) == 400
