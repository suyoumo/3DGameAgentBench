"""In-loop probes (step_until, steer, sampler) must read the same probe as the inspect op when the page has no bridge.

kimik3 T008 (game code in an external game.bundle.js) and opus5.5 U007 (external module main.js) never get
`window.__eval_bridge`. The inspect op then evaluates the read-only probe directly in the page, so the planner sees
`probe.player` and writes `S.__probe.player.x`; step_until, steer and the sampler set `S.__probe = {}` instead, every
steer threw "Cannot read properties of undefined (reading 'x')" and the scenarios ended with errors. The in-page
evaluators are taken from cartographer.py as they run.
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
SAMPLER_JS = _page_js("([inspectCode, totalFrames, everyN, baseFrame]) =>")

# Read-only probe over the exported state only, as planners write it for flat exports (player_x / player_z).
FLAT_PROBE = "(() => { const a = window.__arena_state || {}; return {player: {x: a.player_x ?? null, z: a.player_z ?? null}}; })()"
# Reads a closure variable: only a bridge placed inside the game's own scope can see it.
CLOSURE_PROBE = "({hero: typeof hero !== 'undefined' ? hero : null})"


def _game(with_bridge: bool) -> str:
    bridge = "  window.__eval_bridge = function (__c) { return eval(__c); };\n" if with_bridge else ""
    return (
        "<!doctype html><html><body><script>\n"
        "(function () {\n"
        "  let hero = {x: 3, z: 4};\n"
        "  let f = 0;\n"
        "  const s = window.__arena_state = {player_x: 0, player_z: 0, phase: 'playing'};\n"
        "  function loop() { f++; s.player_x = f * 0.1; requestAnimationFrame(loop); }\n"
        "  requestAnimationFrame(loop);\n"
        f"{bridge}"
        "})();\n"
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


def _load(page, with_bridge: bool):
    page.set_content(_game(with_bridge))
    page.evaluate("window.__step(2)")
    assert page.evaluate("typeof window.__eval_bridge") == ("function" if with_bridge else "undefined")


def test_step_until_reads_the_probe_without_a_bridge(page):
    _load(page, with_bridge=False)
    r = page.evaluate(STEP_UNTIL_JS, ["S.__probe.player.x >= 5", FLAT_PROBE, 600, 6, 40000])
    assert r["ok"] and r["reached"], r
    assert not r.get("expr_error"), r
    assert 45 <= r["stepped"] <= 60, r


def test_steer_reads_the_probe_without_a_bridge(page):
    _load(page, with_bridge=False)
    ev = page.evaluate(STEER_JS, ["const p = S.__probe.player; return p.x < 5 ? ['d'] : 'STOP';", FLAT_PROBE, {}])
    assert ev["ok"], ev                               # was: TypeError reading 'x' of undefined
    assert ev["keys"] == ["d"], ev
    assert ev["snap"]["player"]["x"] is not None, ev


def test_sampler_records_probe_fields_without_a_bridge(page):
    _load(page, with_bridge=False)
    r = page.evaluate(SAMPLER_JS, [FLAT_PROBE, 30, 10, 0])
    assert any(k.startswith("P.") and "player" in k for k in r["numeric_stats"]), r["numeric_stats"]


def test_bridge_still_wins_when_present(page):
    _load(page, with_bridge=True)
    ev = page.evaluate(STEER_JS, ["return [];", CLOSURE_PROBE, {}])
    assert ev["ok"] and ev["snap"]["hero"] == {"x": 3, "z": 4}, ev   # page-level evaluation would give hero: null
