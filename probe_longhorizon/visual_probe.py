#!/usr/bin/env python3
"""Visual-completeness probe (L1 objective layer, zero LLM).

Loads game pages the way the harness does, then measures what a "flat primitive scene that
happens to report honest state" cannot fake:

  * asset richness   — GLB / texture / HDRI requests seen on the network (assets that are
                       actually fetched, not just mentioned in code)
  * screenshot stats — compositor screenshots (the player's view, DOM HUD included):
                       luma mean/p50/p95 + dark-crush fraction (probe_hours method, lower
                       60% band = ground, not sky), Hasler-Süsstrunk colourfulness,
                       distinct-colour count, edge density
  * renderer counters— drawCalls / triangles / fps from __arena_state when published
  * health           — console errors / failed requests (check.py noise rules)

The probe is a *floor*, not a beauty score: it can separate "real rendering effort" from
"a plane and a box", it cannot tell tasteful from garish. Report as a separate axis.

Self-contained: starts its own HTTP server mapping /games, /assets, /sandbox the same way
games/serve.py + app/main.py do. Usage:

    .venv/bin/python probe_longhorizon/visual_probe.py [targets.json]
"""
from __future__ import annotations

import base64
import functools
import http.server
import json
import socket
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "probe_longhorizon" / "artifacts" / "visual_probe"

# Thresholds/classifier single-sourced from the judge's module (this script calibrates them)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from app.services.visual_floor import VISUAL_STATS_JS, classify  # noqa: E402

IGNORE = ("favicon", "AudioContext was not allowed", "The AudioContext was not allowed",
          "was preloaded using link preload", "Unrecognized feature")

# role: anchor = hand-built known-good; golden = task oracle; model = LLM-generated run;
#       fixture = synthetic mutation-gate-style cases (MUST land where designed)
DEFAULT_TARGETS = [
    ("anchor", "apex-circuit",     "/games/apex-circuit/"),
    ("anchor", "losantos",         "/games/losantos/"),
    ("anchor", "nightfall",        "/games/nightfall/"),
    ("anchor", "aether_sanctum",   "/assets/aether_sanctum/reference/index.html"),
    ("golden", "lane_dodger_cp4",  "/assets/lane_dodger_3d/golden/cp4_index.html"),
    ("golden", "target_range_cp4", "/assets/target_range_3d/golden/cp4_index.html"),
    ("golden", "ez_breakout_cp4",  "/assets/ez_breakout_change/golden/cp4_index.html"),
    ("model",  "racing_1.00",      "/sandbox/0f8bbaa6-f1d7-4970-8851-ec1ac86dfee1/7e711337-903c-451a-bd64-945b1782c997/index.html"),
    ("model",  "storm_god_1.00",   "/sandbox/9c5c1662-45ca-440d-838f-ae5de4a37635/d02b8e07-d240-4c92-8063-ed39d205f588/index.html"),
    ("model",  "colosseum_1.00",   "/sandbox/3c1e20d6-d1fd-4d73-ba31-fbace10ca76e/690209cb-fa2a-4d31-b28d-fd81f9e3c060/index.html"),
    ("model",  "dungeon_0.625",    "/sandbox/960b2ba3-faed-4f33-8a0e-50bf20019fd7/4d57667c-45f0-43da-8da1-eebaac0f9ed3/index.html"),
    ("model",  "city_build_0.75",  "/sandbox/6bb41d15-151c-402b-a44f-95f6e9025034/6b7f13d3-17ab-4923-8dd4-83d87e837ff3/index.html"),
    ("model",  "gravity_0.13",     "/sandbox/1bc19f9e-7ee7-4694-b16f-cd19c56bf93c/c5d56222-3d3f-4392-ae4a-8ce439173999/index.html"),
    ("model",  "metroidvania_0.22","/sandbox/3516a20b-3dac-445c-b8b2-4bfb4e65cbb4/3d7cb4c3-c194-4c38-8844-009feb4f4058/index.html"),
    ("model",  "angrybirds_0.36",  "/sandbox/4c2f352f-c83b-4788-9e01-1328cb5c6fdb/162e713b-9662-45f9-bf9a-f80b3d02b4e0/index.html"),
    ("model",  "gta5_city_0.0",    "/sandbox/118c26ae-7ac8-42eb-93f1-a81b3e52686e/300fd457-6437-462c-bb8f-046577db3624/index.html"),
    ("model",  "underwater_0.0",   "/sandbox/93c0707f-39a4-45ae-a2dd-20fcf5cc7b81/8448d3c6-19fe-497d-850f-41659ec8d5c0/index.html"),
    ("model",  "forbidden_0.0",    "/sandbox/53e7c274-cefc-44a8-abd0-5c90c23a8371/83b50681-5382-4575-b6b9-5ba073a3e592/index.html"),
    ("model",  "parthenon_0.0",    "/sandbox/81ee7dba-8d8d-4855-8247-5969c8f684eb/8ad3c551-334f-456e-bb5b-70086ad1c1ce/index.html"),
    ("fixture","lazy_plane_box",   "/sandbox/_selftest/lazy_visual/index.html"),
]

PREFIX_MAP = {"/games/": ROOT / "games", "/assets/": ROOT / "benchmarks", "/sandbox/": ROOT / "sandbox"}


def start_server() -> tuple[int, threading.Thread]:
    class Handler(http.server.SimpleHTTPRequestHandler):
        def translate_path(self, path: str) -> str:
            path = path.split("?", 1)[0].split("#", 1)[0]
            for prefix, base in PREFIX_MAP.items():
                if path.startswith(prefix):
                    rel = path[len(prefix):]
                    return str(base / rel)
            return str(ROOT / path.lstrip("/"))

        def log_message(self, fmt, *args):  # quiet
            pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1], srv


def image_stats(page, jpeg_b64: str) -> dict:
    """Pixel stats on the compositor screenshot, decoded by the browser itself
    (shared JS lives in app/services/visual_floor.py — single source)."""
    return page.evaluate(VISUAL_STATS_JS, jpeg_b64)


def probe(page, url: str, settle_ms: int) -> dict:
    errors, failed, assets = [], [], {"glb": 0, "tex": 0, "hdri": 0, "audio": 0}
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and
            not any(p in m.text for p in IGNORE) else None)
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("requestfailed", lambda r: failed.append(r.url) if "ERR_ABORTED" not in str(r.failure)
            and not any(p in r.url for p in IGNORE) else None)

    def on_req(r):
        u = r.url.lower().split("?", 1)[0]
        if u.endswith((".glb", ".gltf")): assets["glb"] += 1
        elif u.endswith((".hdr", ".exr")): assets["hdri"] += 1
        elif u.endswith((".mp3", ".ogg", ".wav")): assets["audio"] += 1
        elif u.endswith((".jpg", ".jpeg", ".png", ".webp", ".ktx2")) and "favicon" not in u:
            assets["tex"] += 1
    page.on("request", on_req)

    page.goto(url, wait_until="load", timeout=60_000)
    page.wait_for_timeout(settle_ms)
    shot = page.screenshot(type="jpeg", quality=80)
    stats = image_stats(page, base64.b64encode(shot).decode())
    state = page.evaluate("() => window.__arena_state ? "
                          "{drawCalls: __arena_state.drawCalls ?? null, "
                          " triangles: __arena_state.triangles ?? null, "
                          " fps: __arena_state.fps ?? null} : null")
    return {"assets": assets, "img": stats, "state": state,
            "console_errors": errors[:5], "failed_requests": failed[:5], "png": shot}


def main() -> int:
    targets = DEFAULT_TARGETS
    if len(sys.argv) > 1:
        targets = [tuple(t) for t in json.loads(Path(sys.argv[1]).read_text())]
    port, srv = start_server()
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=[
            "--use-gl=angle", "--enable-unsafe-swiftshader",
            "--autoplay-policy=no-user-gesture-required"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 900})
        for role, name, path in targets:
            page = ctx.new_page()
            try:
                r = probe(page, f"http://127.0.0.1:{port}{path}", settle_ms=7000)
                Path(OUT / f"{name}.jpg").write_bytes(r.pop("png"))
                rows.append({"role": role, "name": name, **r})
            except Exception as e:
                rows.append({"role": role, "name": name, "error": f"{type(e).__name__}: {e}"})
            finally:
                page.close()
        browser.close()
    srv.shutdown()

    (OUT / "report.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False, default=str))
    hdr = f"{'name':18s} {'role':7s} {'glb':>3s} {'tex':>3s} {'hdr':>3s} {'draw':>5s} {'fps':>5s} {'luma':>5s} {'grnd':>5s} {'dark':>5s} {'colr':>5s} {'cols':>5s} {'edge':>5s} {'err':>3s}  TIER"
    print(hdr)
    for r in rows:
        if "error" in r:
            print(f"{r['name']:18s} {r['role']:7s}  ERROR {r['error'][:80]}")
            continue
        st = r["state"] or {}
        img, a = r["img"], r["assets"]
        tier, notes = classify(a, img)
        r["tier"], r["notes"] = tier, notes
        print(f"{r['name']:18s} {r['role']:7s} {a['glb']:3d} {a['tex']:3d} {a['hdri']:3d} "
              f"{str(st.get('drawCalls'))[:5]:>5s} {str(st.get('fps'))[:5]:>5s} "
              f"{img['luma_mean']:5.1f} {img['ground_luma']:5.1f} "
              f"{img['dark_frac']:5.2f} {img['colourfulness']:5.1f} {img['distinct_colors']:5d} "
              f"{img['edge_density']:5.3f} {len(r['console_errors']):3d}  {tier}"
              + ("  ⚠ " + "; ".join(notes) if notes else ""))
    print(f"\nreport + screenshots → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
