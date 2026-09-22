"""Diagnostic-only exercise of an existing reviewed adapter; no judge or DB writes.

Runs every saved preparation independently, including those not exposed by the UI.
Never changes the generated code, ready checks, or game files. Input checks are smoke
tests, not rubric judgments. --game-global optionally adds read-only input telemetry.
"""
import argparse
import asyncio
import json
import threading
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import async_playwright

from app.config import browser_launch_args
from app.services.scene_harness import QuietHandler, digest_files, write_json
from app.services.scene_progress import reviewed


SAMPLE = """async ({prepare, ready, observe, gameGlobal}) => {
    const result = prepare ? await (0,eval)(prepare) : null;
    const g = gameGlobal ? window[gameGlobal] : null;
    return {prepare_return:result, ready:(0,eval)(ready), observed:(0,eval)(observe),
      pointer_locked:!!document.pointerLockElement, input_locked:g?.input?.locked ?? null,
      yaw:g?.player?.yaw ?? null, pitch:g?.player?.pitch ?? null};
}"""


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--game-global", default="")
    args = parser.parse_args()
    work = args.attempt.resolve()
    plan, request = reviewed(work)
    root = work / "game"
    hashes = digest_files(work)
    args.output.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/{quote(request['entry'], safe='/')}"
    report = {"attempt": work.name, "purpose": "control diagnostics only; no scoring", "controls": []}
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(args=browser_launch_args())
            try:
                for scene in plan.scenarios:
                    if scene.missing_reason:
                        continue
                    row = {"id": scene.id, "prepare": scene.prepare_js, "errors": []}
                    report["controls"].append(row)
                    context = await browser.new_context(viewport={"width": 1280, "height": 720})
                    page = await context.new_page()
                    page.on("pageerror", lambda error, row=row: row["errors"].append(str(error)))
                    sample = {"prepare": "", "ready": scene.ready_js, "observe": scene.observe_js,
                              "gameGlobal": args.game_global}
                    try:
                        await page.goto(url, wait_until="load")
                        await page.wait_for_function(scene.boot_js, timeout=30000)
                        row["before"] = await page.evaluate(SAMPLE, sample)
                        row["immediate"] = await page.evaluate(SAMPLE, {**sample, "prepare": scene.prepare_js})
                        await page.wait_for_timeout(150)
                        row["after_150ms"] = await page.evaluate(SAMPLE, sample)
                        await page.screenshot(path=str(args.output / f"{scene.id}.png"))
                        await page.keyboard.down("w")
                        await page.wait_for_timeout(250)
                        await page.keyboard.up("w")
                        row["after_move"] = await page.evaluate(SAMPLE, sample)
                        await page.mouse.move(640, 360)
                        await page.mouse.move(740, 360)
                        await page.wait_for_timeout(100)
                        row["after_mouse"] = await page.evaluate(SAMPLE, sample)
                        await page.keyboard.press("Escape")
                        await page.wait_for_timeout(100)
                        row["after_escape"] = await page.evaluate(SAMPLE, sample)
                    except Exception as error:
                        row["error"] = str(error)
                    finally:
                        await context.close()
                    print(json.dumps({"id": scene.id, "ready_immediate": row.get("immediate", {}).get("ready"),
                                      "ready_later": row.get("after_150ms", {}).get("ready"),
                                      "error": row.get("error")}), flush=True)
            finally:
                await browser.close()
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join(timeout=5)
        report["files_unchanged"] = digest_files(work) == hashes
        write_json(args.output / "diagnostics.json", report)
    assert report["files_unchanged"]


if __name__ == "__main__":
    asyncio.run(main())
