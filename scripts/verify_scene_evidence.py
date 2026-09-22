"""Verify accepted artifacts, video playback, responsive evidence UI and live replay."""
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
    parser.add_argument("--replay-timeout", type=float, default=90,
                        help="Maximum seconds for the complete frozen scenario replay")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(base_url=args.url, timeout=30, trust_env=False) as client:
        task = (await client.get(f"/api/eval/{args.task_id}")).json()
        assert task["status"] == "completed", task
        run = task["runs"][0]
        endpoint = f"/api/eval/{args.task_id}/runs/{run['id']}"
        response = await client.get(endpoint + "/replay-evidence")
        response.raise_for_status()
        evidence = response.json()
        source_unchanged = None
        if args.source_root:
            proof_url = evidence["plan_url"].replace("plan.json", "result.json")
            proof = (await client.get(proof_url)).json()
            source_unchanged = digest_files(args.source_root.resolve()) == proof["source_sha256"]
            assert source_unchanged, "Original artifacts changed"
        assert len(evidence["verdicts"]) == len(task["criteria"])
        assert evidence["scenarios"] and evidence["screenshots"]
        assert all(s["criterion_ids"] for s in evidence["screenshots"])
        for shot in evidence["screenshots"]:
            image = await client.get(shot["url"])
            assert image.status_code == 200 and image.content.startswith(b"\x89PNG")
        for scenario in evidence["scenarios"]:
            if scenario.get("missing_reason"):
                continue
            assert scenario["preparation"]["validated"] is True
            assert scenario["video_url"]
            video = await client.get(scenario["video_url"], headers={"Range": "bytes=0-63"})
            assert video.status_code in (200, 206) and video.content.startswith(b"\x1aE\xdf\xa3")
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            errors = []
            try:
                page = await browser.new_page(viewport={"width": 1440, "height": 1100})
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(f"{args.url}/?task={args.task_id}&run={run['id']}", wait_until="networkidle")
                await page.wait_for_selector(".scene-evidence video", state="attached")
                assert await page.locator("#replay-thumbnails button").count() >= 2
                await page.wait_for_function("document.querySelector('#replay-shot').naturalWidth > 0")
                await page.screenshot(path=str(args.output / "desktop.png"), full_page=True)
                played_videos = 0
                for i in range(len(evidence["criteria"])):
                    await page.locator("#replay-rubrics button").nth(i).click()
                    for player in await page.locator(".scene-evidence video").all():
                        await player.evaluate("v => { v.closest('.scene-evidence').open = true; v.muted = true; v.load(); return v.play(); }")
                        await player.evaluate("v => new Promise((resolve,reject) => { const timer=setTimeout(()=>reject(new Error('video not advancing')),10000); v.addEventListener('timeupdate',()=>{if(v.currentTime>.1){clearTimeout(timer);resolve();}},{once:true}); })")
                        assert await player.evaluate("v => Number.isFinite(v.duration) && v.duration > 0")
                        await player.evaluate("v => v.pause()")
                        played_videos += 1
                assert played_videos == sum(bool(s.get('video_url')) for s in evidence['scenarios'])
                await page.set_viewport_size({"width": 390, "height": 844})
                assert await page.locator("#test-replay").evaluate("d => d.scrollWidth <= d.clientWidth + 1")
                await page.screenshot(path=str(args.output / "mobile.png"), full_page=True)
                assert not errors, errors
            finally:
                await browser.close()
        session_response = await client.post(endpoint + "/replay")
        session_response.raise_for_status()
        session_id = session_response.json()["id"]
        frame_count = 0
        try:
            for _ in range(max(1, int(args.replay_timeout / .5))):
                state = (await client.get(f"/api/replays/{session_id}")).json()
                frame = await client.get(f"/api/replays/{session_id}/frame")
                if frame.status_code == 200 and frame.content.startswith(b"\xff\xd8"):
                    frame_count += 1
                if state["status"] in {"completed", "failed", "stopped"}:
                    break
                await asyncio.sleep(.5)
            assert state["status"] == "completed", state
            assert frame_count > 1
        finally:
            await client.delete(f"/api/replays/{session_id}")
        after = (await client.get(f"/api/eval/{args.task_id}")).json()
        assert after == task, "Replay must not change accepted results"
        report = {"task_id": args.task_id, "run_id": run["id"], "score": run["score"],
                  "rubrics": len(evidence["verdicts"]), "scenarios": len(evidence["scenarios"]),
                  "screenshots": len(evidence["screenshots"]),
                  "videos": sum(bool(s.get("video_url")) for s in evidence["scenarios"]),
                  "video_playback": True, "played_videos": played_videos, "mobile_no_overflow": True,
                  "live_replay": state["status"], "live_frames": frame_count,
                  "replay_did_not_change_results": True, "browser_errors": errors}
        report["original_source_unchanged"] = source_unchanged
        (args.output / "verification.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
