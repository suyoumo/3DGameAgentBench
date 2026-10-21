"""Capture the same initial native view for five final artifacts; no gameplay verdicts."""
import argparse
import asyncio
from functools import partial
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.scene_harness import QuietHandler
from playwright.async_api import async_playwright


async def capture(entries, output, checkpoint):
    if len(entries) != 5 or len({e["label"] for e in entries}) != 5:
        raise ValueError("supply five distinct candidates")
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    candidates = []
    async with async_playwright() as api:
        browser = await api.chromium.launch(headless=True)
        try:
            for index, item in enumerate(entries, 1):
                entry = Path(item["entry"]).resolve()
                before = hashlib.sha256(entry.read_bytes()).hexdigest()
                server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler,
                    directory=str(entry.parent), entry_directory=entry.parent))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                context = await browser.new_context(viewport={"width": 1280, "height": 720})
                page = await context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                try:
                    await page.goto(f"http://127.0.0.1:{server.server_port}/{entry.name}", wait_until="load", timeout=30000)
                    await page.wait_for_timeout(1500)
                    image = output / f"A{index:02d}-initial.png"
                    await page.screenshot(path=str(image))
                    observation = {"capture": "Initial native view after load plus 1500ms host wait; no input or bridge",
                        "viewport": [1280, 720], "page_errors": errors,
                        "body_text": await page.locator("body").inner_text(), "not_a_gameplay_verdict": True}
                    observed = output / f"A{index:02d}-observation.json"
                    observed.write_text(json.dumps(observation, ensure_ascii=False, indent=2))
                    assert hashlib.sha256(entry.read_bytes()).hexdigest() == before
                    candidates.append({"label": item["label"], "files": [
                        {"path": str(entry), "checkpoint": checkpoint, "kind": "source", "scope": "Complete final checkpoint entry source; discovery only"},
                        {"path": str(image), "checkpoint": checkpoint, "kind": "image", "scope": "Initial final-checkpoint native view; does not establish later gameplay"},
                        {"path": str(observed), "checkpoint": checkpoint, "kind": "observation", "scope": "Native initial page text and pageerror observations; no gameplay verdict"}]})
                finally:
                    await context.close()
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
        finally:
            await browser.close()
    (output / "candidates.json").write_text(json.dumps(candidates, ensure_ascii=False, indent=2))
    return candidates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entries", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--checkpoint", type=int, required=True)
    args = parser.parse_args()
    result = asyncio.run(capture(json.loads(args.entries.read_text()), args.output, args.checkpoint))
    print(json.dumps({"candidates": len(result), "output": str(args.output)}))


if __name__ == "__main__":
    main()
