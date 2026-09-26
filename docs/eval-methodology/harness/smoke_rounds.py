#!/usr/bin/env python3
"""Deterministic per-round smoke check of every indexed artifact.

For each entry: load it, record page errors / console errors, sample the frame
(blank detection), press Enter/Space + click to start, and measure whether the
frame and window.__arena_state change afterwards.  No LLM involved.

    smoke_rounds.py [--models gpt6,opus5,...] [--tasks T001,U010] [--workers 4]

Appends to OUTPUT_DATA/sota_eval/smoke.jsonl, skipping entries already present.
"""
import argparse
import asyncio
import base64
import json
import sys
import threading
import urllib.parse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "OUTPUT_DATA" / "sota_eval"
NOISE = ("three.min.js", "three.js\" and", "deprecated with r150", "favicon.ico", "GPU stall", "GL Driver Message")

# Decode a screenshot data URL on a 2D canvas and return mean luminance, its stddev and a
# 16x9 luminance thumbnail for cheap frame differencing.
FRAME_STATS_JS = """async (url) => {
  const img = new Image(); img.src = url; await img.decode();
  const c = document.createElement('canvas'); c.width = 160; c.height = 90;
  const g = c.getContext('2d'); g.drawImage(img, 0, 0, 160, 90);
  const d = g.getImageData(0, 0, 160, 90).data;
  let s = 0, s2 = 0; const n = d.length / 4; const thumb = new Array(144).fill(0);
  for (let i = 0; i < n; i++) {
    const y = 0.299*d[4*i] + 0.587*d[4*i+1] + 0.114*d[4*i+2]; s += y; s2 += y*y;
    const px = i % 160, py = Math.floor(i / 160);
    thumb[Math.floor(py/10)*16 + Math.floor(px/10)] += y / 100;
  }
  const m = s / n; return {mean: m, std: Math.sqrt(Math.max(0, s2/n - m*m)), thumb};
}"""
STATE_JS = "() => { try { return JSON.stringify(window.__arena_state ?? null).slice(0, 20000); } catch (e) { return 'ERR'; } }"


def serve_root():
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    handler = partial(Quiet, directory="/")
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def diff(a, b):
    return sum(abs(x - y) for x, y in zip(a["thumb"], b["thumb"])) / len(a["thumb"])


async def check(browser, port, item, shots):
    key, model, rnd, entry, root, overlay = item
    ctx = await browser.new_context(viewport={"width": 1280, "height": 720})
    page = await ctx.new_page()
    # Exports that keep shared assets outside the checkpoint (asset_overlay): serve them
    # at <serve_root>/<rel>/ exactly as the judge staging does.
    for rel, src in (overlay or {}).items():
        prefix = f"http://127.0.0.1:{port}" + urllib.parse.quote(f"{root}/{rel}/")

        def make_handler(prefix, src):
            async def fulfill(route, request):
                rest = urllib.parse.unquote(request.url[len(prefix):].split("?")[0])
                target = Path(src) / rest
                await (route.fulfill(path=str(target)) if target.is_file() else route.continue_())
            return fulfill

        await page.route(prefix + "**", make_handler(prefix, src))
    errors, console = [], []
    page.on("pageerror", lambda e: errors.append(str(e)[:200]))
    page.on("console", lambda m: console.append(m.text[:200]) if m.type == "error"
            and not any(s in m.text for s in NOISE) else None)
    rec = {"key": key, "model": model, "round": rnd, "entry": entry}
    try:
        url = f"http://127.0.0.1:{port}" + urllib.parse.quote(entry)
        resp = await page.goto(url, wait_until="load", timeout=30000)
        rec["http"] = resp.status if resp else None
        await page.wait_for_timeout(3500)

        async def frame(name, save=False):
            jpg = await page.screenshot(type="jpeg", quality=55)
            if save:
                (shots / f"{key}_{model}_r{rnd}_{name}.jpg").write_bytes(jpg)
            return await page.evaluate(FRAME_STATS_JS, "data:image/jpeg;base64," + base64.b64encode(jpg).decode())

        f0 = await frame("load")
        s0 = await page.evaluate(STATE_JS)
        rec["canvas"] = await page.evaluate("() => document.querySelectorAll('canvas').length")
        for k in ("Enter", "Space"):
            await page.keyboard.press(k)
            await page.wait_for_timeout(300)
        await page.mouse.click(640, 400)
        await page.keyboard.down("KeyW")
        await page.wait_for_timeout(1500)
        await page.keyboard.up("KeyW")
        f1 = await frame("started", save=True)
        await page.wait_for_timeout(1500)
        f2 = await frame("later")
        s1 = await page.evaluate(STATE_JS)
        rec.update(load_mean=round(f0["mean"], 1), load_std=round(f0["std"], 1),
                   blank=f0["std"] < 4 and f1["std"] < 4, start_diff=round(diff(f0, f1), 2),
                   motion_diff=round(diff(f1, f2), 2), has_state=s0 not in ("null", "ERR"),
                   state_changed=s0 != s1)
    except Exception as e:
        rec["fatal"] = str(e)[:300]
    rec["page_errors"] = errors[:5]
    rec["n_page_errors"] = len(errors)
    rec["console_errors"] = console[:5]
    rec["n_console_errors"] = len(console)
    await ctx.close()
    return rec


async def main(args):
    from playwright.async_api import async_playwright
    index = json.loads((OUT / "artifact_index.json").read_text())["tasks"]
    models = args.models.split(",")
    tasks = set(args.tasks.split(",")) if args.tasks else None
    out = OUT / "smoke.jsonl"
    done = set()
    if out.exists():
        for line in out.read_text().splitlines():
            r = json.loads(line)
            done.add((r["key"], r["model"], str(r["round"])))
    items = [(k, m, r, e["entry"], e["serve_root"], e.get("asset_overlay")) for k, t in sorted(index.items()) if not tasks or k in tasks
             for m in models for r, e in sorted(t["models"].get(m, {}).get("rounds", {}).items(), key=lambda x: int(x[0]))
             if (k, m, r) not in done]
    print(f"{len(items)} entries to check", flush=True)
    shots = OUT / "smoke_shots"
    shots.mkdir(parents=True, exist_ok=True)
    port = serve_root()
    queue = asyncio.Queue()
    for it in items:
        queue.put_nowait(it)
    lock = asyncio.Lock()
    async with async_playwright() as pw:
        gpu = ["--use-gl=angle", "--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"]

        async def worker():
            browser = await pw.chromium.launch(headless=True, args=gpu)
            n = 0
            while not queue.empty():
                item = queue.get_nowait()
                try:
                    rec = await check(browser, port, item, shots)
                except Exception as e:  # the browser itself died (e.g. GPU process under load): restart, record
                    rec = {"key": item[0], "model": item[1], "round": item[2], "entry": item[3],
                           "fatal": f"browser crashed: {str(e)[:200]}", "page_errors": [], "n_page_errors": 0,
                           "console_errors": [], "n_console_errors": 0}
                    try:
                        await browser.close()
                    except Exception:
                        pass
                    browser = await pw.chromium.launch(headless=True, args=gpu)
                async with lock:
                    with out.open("a") as f:
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n += 1
                if n % 40 == 0:  # recycle to bound memory growth from heavy WebGL pages
                    await browser.close()
                    browser = await pw.chromium.launch(headless=True, args=gpu)
            await browser.close()

        await asyncio.gather(*(worker() for _ in range(args.workers)))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--models", default="gpt6,opus5,kimik3,gpt5.6")
    p.add_argument("--tasks")
    p.add_argument("--workers", type=int, default=4)
    asyncio.run(main(p.parse_args()))
    sys.exit(0)
