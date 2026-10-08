"""Integration test: deployed independent plugin UI in an isolated Chromium browser."""
import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from playwright.async_api import async_playwright

from app.config import browser_launch_args
from app.services.progress_contract import ProgressPlan
from app.services.progress_validation import EVAL
from app.services.scene_harness import digest_files, perform_action, write_json


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job")
    parser.add_argument("--url", default="http://127.0.0.1:8430")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    async with httpx.AsyncClient(base_url=args.url, trust_env=False) as client:
        status = (await client.get(f"/api/progress-plugins/{args.job}")).json()
        catalog = (await client.get(f"/api/progress-plugins/{args.job}/catalog")).json()
        attempt = catalog["attempts"][0]
        package = (await client.get(attempt["plugin_url"])).json()
        plan = ProgressPlan.model_validate(package["plan"])
        source = Path(status["request"]["root"])
        original = digest_files(source)
        results, errors = [], []
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            context = await browser.new_context(viewport={"width": 1500, "height": 1100}, record_video_dir=str(args.output / "videos"))
            try:
                page = await context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(f"{args.url}/?progress_plugin={args.job}")
                if status.get("target_mode") == "automatic":
                    assert status["request"]["targets"] == []
                    discovered = status["discovery"]["map"]["checkpoints"]
                    await page.wait_for_selector("#plugin-discovery [data-checkpoint]")
                    shown = await page.locator("#plugin-discovery [data-checkpoint]").evaluate_all("els => els.map(e => e.dataset.checkpoint)")
                    assert shown == [c["id"] for c in discovered]
                    assert {c.id for c in plan.controls} == set(shown)
                    assert await page.locator("#plugin-targets").get_attribute("required") is None
                    await page.screenshot(path=str(args.output / "discovery-overview.png"), full_page=True)
                await page.locator("#plugin-open").click()
                await page.wait_for_selector("#progress-scenes button")
                for control in plan.controls:
                    if control.id not in package["validated_controls"]:
                        continue
                    await page.locator(f'#progress-scenes button[data-id="{control.id}"]').click()
                    await page.wait_for_function("document.querySelector('#progress-notice').textContent.startsWith('已到达目标')")
                    game = await (await page.locator("#progress-frame").element_handle()).content_frame()
                    row = {"id": control.id, "arrived": json.loads(await page.locator("#progress-after").text_content())}
                    await game.locator("#arena-progress-resume").click()
                    await page.wait_for_function("document.querySelector('#progress-notice').textContent.startsWith('原生操作已接管')")
                    row["running"] = await game.evaluate(EVAL, control.observe_js)
                    for action in control.smoke_actions:
                        await perform_action(page, action)
                    row["after_input"] = await game.evaluate(EVAL, control.observe_js)
                    row["input_validated"] = await game.evaluate("a=>(0,eval)(a.code)(a.before,a.after)",
                        {"code": control.input_check_js, "before": row["running"], "after": row["after_input"]})
                    assert row["input_validated"], row
                    await page.screenshot(path=str(args.output / f"{control.id}.png"))
                    if control.pointer_lock_selector:
                        assert await game.evaluate("!!document.pointerLockElement")
                        await game.evaluate("document.exitPointerLock()")
                        await game.wait_for_function("code => (0,eval)(code)", arg=control.pause_check_js)
                    results.append(row)
                await page.locator("#progress-uninstall").click()
                await page.wait_for_function("document.querySelector('#progress-plugin-status').textContent.startsWith('已卸载')")
                src = await page.locator("#progress-frame").get_attribute("src")
                raw = (await client.get(src)).content
                assert hashlib.sha256(raw).hexdigest() == package["source_sha256"][package["entry"]]
                pristine = await (await page.locator("#progress-frame").element_handle()).content_frame()
                await pristine.wait_for_function("code => (0,eval)(code)", arg=plan.native_boot_js)
                baseline = await pristine.evaluate(EVAL, plan.passive_observe_js)
                for _ in range(2):
                    await page.locator("#progress-install").click()
                    await page.wait_for_function("document.querySelector('#progress-notice').textContent.startsWith('插件已应用，尚未跳转')")
                    game = await (await page.locator("#progress-frame").element_handle()).content_frame()
                    state = await game.evaluate(EVAL, plan.passive_observe_js)
                    assert state == baseline
                await page.locator("#progress-close").click()
                assert await page.locator("#progress-frame").get_attribute("src") is None
                assert not errors, errors
                assert digest_files(source) == original == package["source_sha256"]
            finally:
                await context.close()
                await browser.close()
        write_json(args.output / "verification.json", {"job": args.job, "controls": results,
            "uninstall_exact_bytes": True, "reapply_twice": True, "source_unchanged": True, "browser_errors": errors,
            "note": "Isolated Chromium iframe integration; not a claim that Codex IAB supports pointer lock."})
        print(json.dumps({"controls": len(results), "source_unchanged": True, "uninstall_exact_bytes": True}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
