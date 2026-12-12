"""A key held across a game-triggered navigation must not make the next fresh press an auto-repeat.

Playwright keeps a per-page pressed-key set and reports a keydown for a key it still believes is down as
KeyboardEvent.repeat === true. When the game itself reloads inside a keys/hold step, the step aborts before its
keyup, and every later press of that key reached the new document as a repeat (T145: `if (event.repeat) return`
dropped C, so the expedition reset never ran again and the judge read that as a defect).
"""
from __future__ import annotations

import asyncio
import functools
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.services.lean_assertion.cartographer import _release_keys_across_navigation, _track_pressed_keys

pytest.importorskip("playwright.async_api")

PAGE = """<!doctype html><html><body><script>
window.__log = JSON.parse(sessionStorage.getItem('log') || '[]');
const rec = (s) => { __log.push(s); sessionStorage.setItem('log', JSON.stringify(__log)); };
addEventListener('keydown', e => { rec(e.code + (e.repeat ? ':repeat' : ':fresh'));
  if (e.code === 'KeyN' && !e.repeat && !sessionStorage.getItem('navigated')) {
    sessionStorage.setItem('navigated', '1'); location.reload(); } });
addEventListener('keyup', e => rec(e.code + ':up'));
</script></body></html>"""


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def url(tmp_path_factory):
    d = tmp_path_factory.mktemp("navkeys")
    (d / "index.html").write_text(PAGE, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(d)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/index.html"
    server.shutdown()


async def _run(url: str, release: bool) -> tuple[list[str], list[str]]:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            pressed = _track_pressed_keys(page)
            await page.goto(url)
            await page.keyboard.down("n")  # the game reloads on this press; the step never sends its keyup
            await page.wait_for_load_state("load")
            await page.wait_for_function("document.readyState === 'complete' && Array.isArray(window.__log)")
            released = await _release_keys_across_navigation(page, pressed) if release else []
            await page.keyboard.down("n")
            await page.keyboard.up("n")
            return await page.evaluate("window.__log"), released
        finally:
            await browser.close()


def test_without_release_the_next_press_is_a_repeat(url):
    log, _ = asyncio.run(_run(url, release=False))
    assert log == ["KeyN:fresh", "KeyN:repeat", "KeyN:up"]


def test_release_makes_the_next_press_fresh_and_the_new_document_sees_no_keyup(url):
    log, released = asyncio.run(_run(url, release=True))
    assert released == ["n"]
    assert log == ["KeyN:fresh", "KeyN:fresh", "KeyN:up"]


def test_tracking_follows_down_and_up(url):
    async def go():
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                pressed = _track_pressed_keys(page)
                await page.set_content("<body></body>")
                await page.keyboard.down("a")
                await page.keyboard.down("ArrowLeft")
                await page.keyboard.up("a")
                snapshot = set(pressed)
                await page.keyboard.press("b")
                return snapshot, set(pressed), await _release_keys_across_navigation(page, pressed), set(pressed)
            finally:
                await browser.close()

    mid, after_press, released, after = asyncio.run(go())
    assert mid == {"ArrowLeft"} and after_press == {"ArrowLeft"}
    assert released == ["ArrowLeft"] and after == set()
