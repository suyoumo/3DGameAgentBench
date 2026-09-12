"""Render one published checkpoint in real Chrome before it is trusted.

Session-backed harnesses that drive an external app-server cannot expose a
CLI-only headless browser backend, so the arena renders their checkpoints
itself.  Nothing here is specific to one adapter: it takes a checkpoint
root and an entry path, and returns bounded evidence.
"""

import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import sys
import threading
from pathlib import Path

from arena_authoring.config import settings
from arena_authoring.services.browser import browser_launch_args

EVIDENCE_TEXT_CAP = 800
# A launch can time out under transient machine load while the product under
# validation is fine (three concurrent batches once starved Chrome for the
# full 180s Playwright default).  Only launch TIMEOUTS are retried, and never
# what the page then reports: a launch timeout is infrastructure, a console
# error is a product verdict.  Other launch failures, such as Playwright's
# "BrowserType.launch: Executable doesn't exist", are deterministic and fail
# fast instead of burning the retry budget, so both markers must match.
LAUNCH_RETRY_ATTEMPTS = 3
LAUNCH_TIMEOUT_SECONDS = 60
LAUNCH_RETRY_BASE_DELAY_SECONDS = 10
DEFAULT_BROWSER_EXECUTABLES = (
    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
    Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
)


class CheckpointValidationError(RuntimeError):
    """One checkpoint render failure with a stable arena-facing code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _clip(value: object, cap: int = EVIDENCE_TEXT_CAP) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            text = str(value)
    return text if len(text) <= cap else text[:cap] + "…"


def render_browser_executable() -> str:
    # The setting keeps its zcode_ prefix: renaming it would force a
    # migration on existing installs for no behavioural gain.  Every
    # session-backed adapter shares this one browser configuration.
    configured = settings.zcode_browser_executable
    if configured is not None:
        candidate = configured.expanduser()
        if not candidate.is_file():
            raise CheckpointValidationError(
                "zcode_browser_missing",
                f"Configured browser executable was not found: {candidate}",
            )
        return str(candidate.resolve())
    # Prefer Playwright's browser-for-testing binary.  It is isolated from the
    # user's normal Chrome app/profile, so headless validation cannot make
    # LaunchServices route a GUI launch into a hidden test instance.
    managed_candidates: list[Path] = []
    if sys.platform == "darwin":
        managed_candidates.extend(
            Path.home().glob(
                "Library/Caches/ms-playwright/chromium-*/chrome-mac-arm64/"
                "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
            )
        )
    elif sys.platform.startswith("linux"):
        for root in (
            Path.home() / ".cache" / "ms-playwright",
            Path.home() / ".local" / "share" / "ms-playwright",
        ):
            managed_candidates.extend(root.glob("chromium-*/chrome-linux/chrome"))
    elif os.name == "nt":
        managed_candidates.extend(
            Path.home().glob(
                "AppData/Local/ms-playwright/chromium-*/chrome-win/chrome.exe"
            )
        )
    managed = next(iter(sorted((path for path in managed_candidates if path.is_file()), reverse=True)), None)
    if managed is not None:
        return str(managed.resolve())
    bundled = next((path for path in DEFAULT_BROWSER_EXECUTABLES if path.is_file()), None)
    if bundled is not None:
        return str(bundled)
    discovered = next(
        (path for name in ("google-chrome", "chromium", "chromium-browser", "msedge") if (path := shutil.which(name))),
        None,
    )
    if discovered is None:
        raise CheckpointValidationError("zcode_browser_missing", "No Chrome, Chromium, or Edge executable was found")
    return discovered


class _QuietCheckpointHandler(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path.split("?", 1)[0] == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, _format: str, *_args: object) -> None:
        return


def _is_launch_timeout(error: Exception) -> bool:
    message = str(error)
    return "BrowserType.launch" in message and "Timeout" in message


async def _launch_browser_with_retry(playwright: object, browser_executable: str):
    """Launch Chrome, retrying only launch-time timeout failures."""
    for attempt in range(LAUNCH_RETRY_ATTEMPTS):
        try:
            return await playwright.chromium.launch(
                headless=True,
                executable_path=browser_executable,
                args=browser_launch_args(),
                timeout=LAUNCH_TIMEOUT_SECONDS * 1000,
            )
        except Exception as error:
            if attempt == LAUNCH_RETRY_ATTEMPTS - 1 or not _is_launch_timeout(error):
                raise
            await asyncio.sleep(LAUNCH_RETRY_BASE_DELAY_SECONDS * (attempt + 1))
    raise AssertionError("launch retry loop must return or raise")


async def validate_rendered_checkpoint(
    checkpoint_root: Path,
    entry_path: str,
    evidence_directory: Path,
    attempt_id: str,
    *,
    enabled: bool | None = None,
    browser_timeout_seconds: int | None = None,
) -> dict:
    """Render one immutable checkpoint in real Chrome before DB publication."""
    if not (settings.zcode_browser_validation if enabled is None else enabled):
        return {"ok": True, "skipped": True}
    timeout_seconds = (
        settings.zcode_browser_timeout_seconds
        if browser_timeout_seconds is None
        else browser_timeout_seconds
    )
    browser_executable = render_browser_executable()
    evidence_directory.mkdir(parents=True, exist_ok=True)
    screenshot_path = evidence_directory / f"render-{attempt_id}.png"
    evidence_path = evidence_directory / f"render-{attempt_id}.json"
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        partial(_QuietCheckpointHandler, directory=str(checkpoint_root.resolve())),
    )
    server.daemon_threads = True
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    port = int(server.server_address[1])
    url = f"http://127.0.0.1:{port}/{entry_path}"
    evidence: dict[str, object] = {
        "ok": False,
        "entry_path": entry_path,
        "browser": Path(browser_executable).name,
    }
    try:
        from playwright.async_api import async_playwright

        console_errors: list[str] = []
        page_errors: list[str] = []
        failed_requests: list[str] = []
        timeout_ms = timeout_seconds * 1000
        async with async_playwright() as playwright:
            browser = await _launch_browser_with_retry(playwright, browser_executable)
            try:
                context = await browser.new_context(
                    viewport={
                        "width": settings.playwright_viewport_width,
                        "height": settings.playwright_viewport_height,
                    },
                )
                page = await context.new_page()
                await page.add_init_script("""(() => {
                    const originalGetContext = HTMLCanvasElement.prototype.getContext;
                    const observedContexts = new WeakMap();
                    window.__arena_browser_contexts = observedContexts;
                    HTMLCanvasElement.prototype.getContext = function(type, ...args) {
                        const context = originalGetContext.call(this, type, ...args);
                        if (context) observedContexts.set(this, String(type).toLowerCase());
                        return context;
                    };
                })()""")
                page.on(
                    "console",
                    lambda message: console_errors.append(_clip(message.text, 300))
                    if message.type == "error" else None,
                )
                page.on("pageerror", lambda error: page_errors.append(_clip(error, 300)))
                page.on(
                    "requestfailed",
                    lambda request: failed_requests.append(
                        _clip(f"{request.url}: {request.failure}", 300)
                    ),
                )
                page.on(
                    "response",
                    lambda response: failed_requests.append(_clip(f"{response.status} {response.url}", 300))
                    if response.status >= 400 else None,
                )
                await page.goto(url, wait_until="load", timeout=timeout_ms)
                await page.wait_for_function(
                    """() => [...document.querySelectorAll('canvas')].some(canvas => {
                        const contextType = window.__arena_browser_contexts?.get(canvas);
                        return canvas.width > 0 && canvas.height > 0
                            && ['webgl', 'webgl2', 'webgpu'].includes(contextType);
                    })""",
                    timeout=timeout_ms,
                )
                initial_state = await page.evaluate("""() => {
                    if (window.__arena_state === undefined) {
                        return {available: false, value: null, error: null};
                    }
                    try {
                        return {
                            available: true,
                            value: JSON.parse(JSON.stringify(window.__arena_state)),
                            error: null,
                        };
                    } catch (error) {
                        return {available: true, value: null, error: String(error)};
                    }
                }""")
                canvas = await page.evaluate("""() => {
                    const canvases = [...document.querySelectorAll('canvas')];
                    const backends = canvases.map(canvas => {
                        const contextType = window.__arena_browser_contexts?.get(canvas);
                        return {
                            canvas,
                            backend: contextType === 'webgpu'
                                ? 'webgpu'
                                : ['webgl', 'webgl2'].includes(contextType)
                                    ? 'webgl'
                                    : null,
                        };
                    });
                    const rendered = backends.find(item => item.backend);
                    const selected = rendered || backends.sort(
                        (a, b) => b.canvas.width * b.canvas.height - a.canvas.width * a.canvas.height
                    )[0];
                    return selected ? {
                        width: selected.canvas.width,
                        height: selected.canvas.height,
                        backend: selected.backend,
                        webgl: selected.backend === 'webgl',
                        webgpu: selected.backend === 'webgpu',
                        count: canvases.length,
                    } : null;
                }""")
                frames = await page.evaluate("""() => new Promise(resolve => {
                    let count = 0;
                    const started = performance.now();
                    const tick = () => {
                        count += 1;
                        performance.now() - started < 750 ? requestAnimationFrame(tick) : resolve(count);
                    };
                    requestAnimationFrame(tick);
                })""")
                await page.keyboard.down("KeyW")
                await page.wait_for_timeout(300)
                await page.keyboard.up("KeyW")
                after_key_state = await page.evaluate("""() => {
                    if (window.__arena_state === undefined) {
                        return {available: false, value: null, error: null};
                    }
                    try {
                        return {
                            available: true,
                            value: JSON.parse(JSON.stringify(window.__arena_state)),
                            error: null,
                        };
                    } catch (error) {
                        return {available: true, value: null, error: String(error)};
                    }
                }""")
                await page.screenshot(path=str(screenshot_path))
                await context.close()
            finally:
                await browser.close()
        evidence.update({
            "ok": bool(
                isinstance(canvas, dict)
                and canvas.get("backend") in {"webgl", "webgpu"}
                and int(canvas.get("width") or 0) > 0
                and int(canvas.get("height") or 0) > 0
                and int(frames or 0) >= 5
                and not console_errors
                and not page_errors
                and not failed_requests
            ),
            "canvas": canvas,
            "frames_750ms": frames,
            "state_available": bool(initial_state.get("available")),
            "state_initial": _clip(initial_state.get("value"), 4000),
            "state_after_w": _clip(after_key_state.get("value"), 4000),
            "state_capture_errors": [
                _clip(item, 300)
                for item in (initial_state.get("error"), after_key_state.get("error"))
                if item
            ],
            "console_errors": console_errors[:8],
            "page_errors": page_errors[:8],
            "failed_requests": failed_requests[:8],
            "screenshot": screenshot_path.name,
        })
    except Exception as error:
        evidence["fatal"] = _clip(error, 1000)
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)
        evidence_path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
    if not evidence["ok"]:
        raise CheckpointValidationError(
            "browser_validation_failed",
            f"Chrome could not verify {entry_path}; see {evidence_path.name}",
        )
    return evidence
