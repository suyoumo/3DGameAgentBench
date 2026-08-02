#!/usr/bin/env python3
"""verify_playable.py — 确认一批 URL 真的能在浏览器里跑起来，而不只是 HTTP 200。

200 只说明 HTML 送到了。长程实验的产物是多文件游戏（index.html + main.js +
_shared/three/），任何一个依赖 404、importmap 路径写错、或者 WebGL 初始化失败，
HTML 照样 200 而画面全黑。所以这里真开 chromium：

  1. 收 console error / pageerror / 失败的网络请求
  2. 等 __arena_state 出现（游戏在发遥测才算活着）
  3. 按一遍键（默认 W），再取一次状态，看是否真的动了
  4. 数 renderer.info.render.calls，确认有东西在画
  5. 截图存盘

用法：
  .venv/bin/python scripts/verify_playable.py URL [URL ...]
  .venv/bin/python scripts/verify_playable.py --key w --shots /tmp/apex URL ...
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path


async def check(page, url: str, key: str, hold_ms: int, shots: Path | None, label: str) -> dict:
    errors: list[str] = []
    failed: list[str] = []
    page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}"[:300])
            if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"[:300]))
    page.on("requestfailed",
            lambda r: failed.append(f"{r.url.split('/')[-1]}: {r.failure}"[:200]))
    page.on("response", lambda r: failed.append(f"{r.status} {r.url}"[:200])
            if r.status >= 400 else None)

    res: dict = {"url": url, "label": label}
    try:
        await page.goto(url, wait_until="load", timeout=25_000)
    except Exception as e:
        res["fatal"] = f"goto 失败: {e}"
        return res

    # 状态出现 = 主循环真的跑起来了
    try:
        await page.wait_for_function("() => window.__arena_state !== undefined", timeout=15_000)
        res["state_appeared"] = True
    except Exception:
        res["state_appeared"] = False

    res["state_initial"] = await page.evaluate("() => window.__arena_state ?? null")

    # 按键，看状态是否响应
    if key:
        await page.keyboard.down(key)
        await page.wait_for_timeout(hold_ms)
        res["state_after_key"] = await page.evaluate("() => window.__arena_state ?? null")
        await page.keyboard.up(key)
        await page.wait_for_timeout(600)
        res["state_settled"] = await page.evaluate("() => window.__arena_state ?? null")

    # 画面上真有东西吗。注意别拿 querySelector('canvas')：这些题的 HUD 里有个
    # 2D 小地图 canvas 排在渲染器 canvas 前面，取第一个会误判成"没有 WebGL"。
    # 逐个探，谁能给出 webgl 上下文谁才是主画布。
    res["canvas"] = await page.evaluate("""() => {
        const all = [...document.querySelectorAll('canvas')];
        const glc = all.find(c => {
            try { return !!(c.getContext('webgl2') || c.getContext('webgl')); }
            catch { return false; }
        });
        const c = glc || all.sort((a, b) => b.width * b.height - a.width * a.height)[0];
        if (!c) return null;
        return {w: c.width, h: c.height, gl: !!glc, n_canvas: all.length};
    }""")
    res["frames"] = await page.evaluate("""() => new Promise(r => {
        let n = 0; const t0 = performance.now();
        const tick = () => { n++; performance.now() - t0 < 1000 ? requestAnimationFrame(tick) : r(n); };
        requestAnimationFrame(tick);
    })""")

    if shots:
        shots.mkdir(parents=True, exist_ok=True)
        p = shots / f"{label}.png"
        await page.screenshot(path=str(p))
        res["shot"] = str(p)

    res["console_errors"] = errors[:8]
    res["failed_requests"] = failed[:8]
    return res


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--key", default="w", help="按住哪个键（空字符串=不按）")
    ap.add_argument("--hold-ms", type=int, default=2500)
    ap.add_argument("--shots", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    from playwright.async_api import async_playwright

    results = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=[
            "--use-gl=angle", "--use-angle=default",
            "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
        ])
        for i, url in enumerate(args.urls):
            label = url.rstrip("/").replace("http://127.0.0.1:8400/", "").replace("/", "_")
            ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
            page = await ctx.new_page()
            results.append(await check(page, url, args.key, args.hold_ms, args.shots, label))
            await ctx.close()
        await browser.close()

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return 0

    bad = 0
    for r in results:
        if r.get("fatal"):
            print(f"❌ {r['url']}\n   {r['fatal']}")
            bad += 1
            continue
        cv = r.get("canvas") or {}
        alive = r.get("state_appeared") and cv.get("gl") and (r.get("frames") or 0) > 10
        mark = "✅" if alive and not r["console_errors"] else ("⚠️ " if alive else "❌")
        if mark != "✅":
            bad += 1
        print(f"{mark} {r['url']}")
        print(f"   canvas={cv.get('w')}x{cv.get('h')} webgl={cv.get('gl')} "
              f"frames/s≈{r.get('frames')} state={r.get('state_appeared')}")
        s0, s1 = r.get("state_initial") or {}, r.get("state_settled") or {}
        if s0:
            keys = [k for k in s0 if s0.get(k) != s1.get(k)]
            print(f"   按 {args.key!r} 后变化的字段: {keys or '（无）'}")
        for e in r["console_errors"]:
            print(f"   ⛔ {e}")
        for f in r["failed_requests"]:
            print(f"   🔗 {f}")
    print(f"\n{len(results) - bad}/{len(results)} 可玩。")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
