"""step_until / steer stall detection must not trust a probe that holds no data.

T026: the Stage-1 probe read closure variables the bridge could not reach, so every field was null.
Stall detection compared only the probe, which never changes, so all 7 `step_until` waits for
`S.night === 2` were declared stalled at frame 480 while the game was still running night 1; no
night-2 evidence was ever captured. The in-page evaluators are taken from cartographer.py as they run.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.services.lean_assertion import STEPPED_CLOCK_JS, cartographer

sync_api = pytest.importorskip("playwright.sync_api")


def _page_js(prefix: str) -> str:
    tree = ast.parse(Path(cartographer.__file__).read_text(encoding="utf-8"))
    found = [n.value for n in ast.walk(tree)
             if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.lstrip().startswith(prefix)]
    assert len(found) == 1, f"expected one evaluator starting with {prefix!r}, found {len(found)}"
    return found[0]


STEP_UNTIL_JS = _page_js("([expr, inspectCode, maxFrames, stepSize, maxWallMs]) =>")
STEER_JS = _page_js("([body, inspectCode, mem]) =>")

# The closure variable `hero` is invisible to a script-level bridge, so the probe below reads only nulls.
DEAD_PROBE = "({hero: typeof hero !== 'undefined' ? hero : null, gold: typeof gold !== 'undefined' ? gold : null})"


def _game(moving: bool) -> str:
    tick = (
        "f++; s.enemyX = (f * 7) % 97; if (f >= 1200) { s.night = 2; s.phase = 'ready'; }"
        if moving else "f++;"
    )
    return (
        "<!doctype html><html><body><script>\n"
        "(function () {\n"
        "  let hero = {x: 3, z: 4};\n"
        "  let f = 0;\n"
        "  const s = window.__arena_state = {night: 1, phase: 'playing', enemyX: 0};\n"
        f"  function loop() {{ {tick} requestAnimationFrame(loop); }}\n"
        "  requestAnimationFrame(loop);\n"
        "})();\n"
        "window.__eval_bridge = function (__c) { return eval(__c); };\n"
        "</script></body></html>"
    )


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


def _load(page, moving: bool):
    page.set_content(_game(moving))
    page.evaluate("window.__step(2)")
    assert page.evaluate(f"window.__eval_bridge('(' + {DEAD_PROBE!r} + ')')") == {"hero": None, "gold": None}


def test_dead_probe_does_not_stall_a_game_that_is_still_moving(page):
    _load(page, moving=True)
    r = page.evaluate(STEP_UNTIL_JS, ["S.night === 2 && S.phase === 'ready'", DEAD_PROBE, 2400, 15, 40000])
    assert r["ok"] and r["reached"], r
    assert not r.get("stalled")
    assert 1185 <= r["stepped"] <= 1215, r
    assert r["end_probe"]["night"] == 2              # the exported state is reported when the probe is empty


def test_a_frozen_game_still_stalls(page):
    _load(page, moving=False)
    r = page.evaluate(STEP_UNTIL_JS, ["S.night === 2", DEAD_PROBE, 2400, 15, 40000])
    assert r["ok"] and not r["reached"] and r.get("stalled"), r
    assert 480 <= r["stepped"] < 600, r


def test_steer_signature_follows_the_state_when_the_probe_is_empty(page):
    _load(page, moving=True)
    sigs = []
    for _ in range(3):
        ev = page.evaluate(STEER_JS, ["return ['ArrowRight'];", DEAD_PROBE, {}])
        assert ev["ok"], ev
        sigs.append(ev["sig"])
        page.evaluate("window.__step(10)")
    assert len(set(sigs)) == 3, sigs                  # the probe alone would give the same signature every time
    assert '"enemyX"' in sigs[0]


def test_steer_signature_still_uses_a_live_probe_player(page):
    _load(page, moving=True)
    live = "({player: {x: 3, z: 4}, hp: 10})"         # constant player: a standing player is a stall
    sigs = []
    for _ in range(2):
        ev = page.evaluate(STEER_JS, ["return [];", live, {}])
        sigs.append(ev["sig"])
        page.evaluate("window.__step(10)")
    assert sigs[0] == sigs[1] == '{"x":3,"z":4}', sigs
