"""Exercise the manual progress UI against an existing task, without any judging."""
import argparse
import asyncio
import json
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

from app.config import browser_launch_args
from app.services.scene_harness import digest_files


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_id")
    parser.add_argument("--url", default="http://127.0.0.1:8430")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-root", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(base_url=args.url, timeout=60, trust_env=False) as client:
        before = (await client.get(f"/api/eval/{args.task_id}")).json()
        run = before["runs"][0]
        root = Path("sandbox") / args.task_id
        hashes = digest_files(root.resolve())
        original = digest_files(args.source_root.resolve()) if args.source_root else None
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            errors, checked = [], []
            try:
                page = await browser.new_page(viewport={"width": 1500, "height": 1100})
                page.on("pageerror", lambda e: errors.append(str(e)))
                await page.goto(f"{args.url}/?task={args.task_id}&run={run['id']}&panel=progress", wait_until="domcontentloaded")
                await page.wait_for_selector("#progress-scenes button")
                buttons = page.locator("#progress-scenes button")
                for i in range(await buttons.count()):
                    button = buttons.nth(i)
                    sid = await button.get_attribute("data-id")
                    await button.click()
                    await page.wait_for_function("!document.querySelector('#progress-jump').disabled", timeout=45000)
                    assert (await page.locator('#progress-notice').text_content()).startswith('目标状态校验通过'), {
                        'scenario': sid, 'notice': await page.locator('#progress-notice').text_content()}
                    state = json.loads(await page.locator("#progress-after").text_content())
                    checked.append({"id": sid, "state": state})
                # Exercise native input after a jump when this supplied game has a victory fixture.
                victory = page.locator('#progress-scenes button[data-id="c7_victory"]')
                interactive = None
                if await victory.count():
                    await victory.click()
                    await page.wait_for_function("document.querySelector('#progress-notice').textContent.startsWith('目标状态校验通过')")
                    iframe = await page.locator("#progress-frame").element_handle()
                    game = await iframe.content_frame()
                    await page.locator("#progress-focus").click()
                    await page.keyboard.press("p")
                    await game.wait_for_function("window.__arena_state.gamePhase === 'playing'")
                    box = await iframe.bounding_box()
                    await page.mouse.click(box['x'] + box['width']/2, box['y'] + box['height']/2)
                    await game.wait_for_function("window.__arena_state.gamePhase === 'victory'")
                    await page.locator("#progress-inspect").click()
                    await page.wait_for_function("JSON.parse(document.querySelector('#progress-current').textContent).arena.gamePhase === 'victory'")
                    interactive = "normal keyboard/mouse reached victory; current-state readback verified"
                await page.locator("#progress-scenes button").first.click()
                await page.wait_for_function("document.querySelector('#progress-notice').textContent.startsWith('目标状态校验通过')")
                await page.locator("#scene-progress").evaluate("d=>d.scrollTop=0")
                await page.screenshot(path=str(args.output / "desktop.png"), full_page=True)
                await page.set_viewport_size({"width": 390, "height": 844})
                assert await page.locator("#scene-progress").evaluate("d=>d.scrollWidth <= d.clientWidth+1")
                await page.screenshot(path=str(args.output / "mobile.png"), full_page=True)
                frame_src = await page.locator("#progress-frame").get_attribute("src")
                session_id = frame_src.split('/scene-preview/')[1].split('/')[0]
                async with page.expect_response(lambda r: r.request.method == 'DELETE' and session_id in r.url):
                    await page.locator("#progress-close").click()
                assert await page.locator("#progress-frame").get_attribute("src") is None
                assert (await client.get(frame_src)).status_code == 404
                assert not errors, errors
            finally:
                await browser.close()
        after = (await client.get(f"/api/eval/{args.task_id}")).json()
        assert before == after, "Manual jumps changed evaluation results"
        assert digest_files(root.resolve()) == hashes, "Manual jumps changed frozen files"
        if args.source_root:
            assert digest_files(args.source_root.resolve()) == original
        report = {"task_id": args.task_id, "scenes_checked": checked, "interactive": interactive,
                  "mobile_no_overflow": True, "session_closed": True, "files_and_scores_unchanged": True,
                  "browser_errors": errors}
        (args.output / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"scenes": len(checked), "interactive": interactive, "unchanged": True}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
