"""Sweep a game's sky through a list of hours, screenshotting and measuring each one.

The question this answers: "which hour of the day is this level actually *playable* at, and how long
can the clock run before the answer becomes no." Reasoning about it from the lighting ramp does not
work — I tried, and picked 18:05 for golden hour when 18:00 is already sunset — because the ramp is
keyed on `sin(solar elevation)` and the interesting half of it is compressed into about thirty
minutes of game time.

Two numbers per hour, both measured on the lower 60% of the frame (the playfield, excluding the sky,
because a bright sky over a black yard is the exact failure being diagnosed):

  luma   mean perceptual brightness, 0..1. Below ~0.06 the ground is not readable.
  p95    95th-percentile luma — how bright the *brightest* playfield content is. A low mean with a
         high p95 is a scene lit only by emissives, which is what a dark yard with lit windows is.

Usage:
  probe_hours.py /games/nightfall/ 17.0,17.5,18.0,18.5,19.0
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "games" / "artifacts" / "hours"

# Measured in-page on a downscaled compositor screenshot. Downscaling first is what makes this cheap
# enough to run per hour: 160x90 is 14,400 samples, which is plenty for a mean and a percentile.
MEASURE = """async (dataUrl) => {
  const img = await createImageBitmap(await (await fetch(dataUrl)).blob());
  const w = 160, h = 90;
  const cv = new OffscreenCanvas(w, h);
  const ctx = cv.getContext('2d');
  ctx.drawImage(img, 0, 0, w, h);
  // Lower 60% only: the sky is not the playfield, and including it hides exactly the problem.
  const y0 = Math.floor(h * 0.4);
  const d = ctx.getImageData(0, y0, w, h - y0).data;
  const lumas = [];
  for (let i = 0; i < d.length; i += 4) {
    lumas.push((0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2]) / 255);
  }
  lumas.sort((a, b) => a - b);
  const mean = lumas.reduce((s, v) => s + v, 0) / lumas.length;
  return {
    luma: +mean.toFixed(4),
    p95: +lumas[Math.floor(lumas.length * 0.95)].toFixed(4),
    p50: +lumas[Math.floor(lumas.length * 0.50)].toFixed(4),
    samples: lumas.length,
  };
}"""

SKY_STATE = """() => {
  const s = window.__game?.sky;
  if (!s) return {error: 'no __game.sky'};
  const lights = [];
  window.__game.engine.scene.traverse((o) => {
    if (o.isDirectionalLight || o.isHemisphereLight) {
      lights.push({t: o.type.replace('Light', ''), i: +o.intensity.toFixed(3)});
    }
  });
  return {
    hour: +s.hour.toFixed(3),
    sunY: +s.sunDirection.y.toFixed(4),
    night: +s.nightFactor.toFixed(3),
    env: +(window.__game.engine.scene.environmentIntensity ?? 0).toFixed(3),
    lights,
  };
}"""


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else "/games/nightfall/"
    hours = [float(h) for h in (sys.argv[2] if len(sys.argv) > 2 else "17,18,19").split(",")]
    settle = int(sys.argv[3]) if len(sys.argv) > 3 else 9000
    OUT.mkdir(parents=True, exist_ok=True)

    rows = []
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=[
            "--use-gl=angle", "--enable-unsafe-swiftshader",
            "--autoplay-policy=no-user-gesture-required",
        ])
        pg = b.new_page(viewport={"width": 1600, "height": 900})
        pg.goto(f"http://127.0.0.1:8800{path}", wait_until="load", timeout=60_000)
        pg.wait_for_timeout(settle)

        # Freeze the clock, or every screenshot lands at a slightly different hour than requested.
        pg.evaluate("() => { window.__game.frozen = true; }")

        for hour in hours:
            # setHour is the whole point: it retints sun, hemi, fog, stars and rebakes the env probe,
            # so stepping it is equivalent to letting the match run to that time.
            pg.evaluate("(h) => window.__game.sky.setHour(h)", hour)
            pg.wait_for_timeout(700)   # let the PMREM rebake and a few frames land
            shot = OUT / f"h{hour:05.2f}".replace(".", "_")
            png = shot.with_suffix(".png")
            pg.screenshot(path=str(png), type="png")
            data_url = "data:image/png;base64," + __import__("base64").b64encode(
                png.read_bytes()).decode()
            m = pg.evaluate(MEASURE, data_url)
            s = pg.evaluate(SKY_STATE)
            rows.append({"hour": hour, **s, **m, "shot": str(png.relative_to(ROOT))})
            print(f"{hour:6.2f}  sunY {s['sunY']:+.4f}  night {s['night']:.2f}  "
                  f"luma {m['luma']:.4f}  p50 {m['p50']:.4f}  p95 {m['p95']:.4f}  "
                  f"lights {s['lights']}", flush=True)

        b.close()

    (OUT / "sweep.json").write_text(json.dumps(rows, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
