"""Visual floor — L1 objective visual-completeness layer (zero LLM, zero deps).

A *floor*, not a beauty score: it separates "real rendering effort" from "a plane and a
box with honest telemetry". It cannot tell tasteful from garish — the garish-noise check
is a reverse flag only. Reported as a separate evidence axis (`scene_info["visual_floor"]`),
NEVER folded into criterion scores.

Calibrated 2026-07-31 on probe_longhorizon/artifacts/visual_probe/ (21 pages: 4 hand-built
anchors, 3 goldens, 12 model runs incl. score-0 runs, 1 synthetic lazy fixture). If you
retune these constants, re-run `probe_longhorizon/visual_probe.py` and record the table.

Tier semantics:
  sub-floor    every channel says empty: no fetched GLB/texture/HDRI AND almost no colours
               AND almost no edges. A 2D game with zero GLB still passes on colours/edges —
               the bar is "not visually lazy", not "uses assets".
  normal       clears the floor.
  anchor-class reaches the hand-built band (anchors measured: colours 430–700, edge 0.067–0.171).
"""

# --- thresholds (see module docstring for calibration provenance) ---
# sub-floor = the SCREENSHOT itself says empty: almost no colours AND almost no edges.
#   Asset counts are advisory only — "requested a GLB" is not "rendered something":
#   underwater_0.0 requested 4 GLBs and still drew a near-blank white page.
#   Margin note: the lazy plane+box fixture measures colors=52/edge=0.005; minimal goldens
#   measure colors 50–90/edge 0.008–0.033. At the boundary the edge channel discriminates
#   (0.005 vs 0.008). This is a report flag, not a pass/fail gate — borderline normal is OK.
FLOOR_COLORS = 55        # lazy fixture 52 (must fail); goldens 50–90 rescued by edge >= FLOOR_EDGE
FLOOR_EDGE = 0.006       # goldens measured 0.008–0.033; lazy fixture 0.005 (must fail)
ANCHOR_COLORS = 400
ANCHOR_EDGE = 0.06
# garish-noise reverse check (NOT a positive score): loud colours + flat edges + crushed darks.
# Single-sample and known-unstable (a game's lighting can swing dark_frac between runs) —
# treat the flag as advisory for human review, never as a gate.
GARISH_COLOUR = 70
GARISH_EDGE = 0.03
GARISH_DARK = 0.05

ASSET_EXTS = {
    "glb": (".glb", ".gltf"),
    "hdri": (".hdr", ".exr"),
    "audio": (".mp3", ".ogg", ".wav"),
    "tex": (".jpg", ".jpeg", ".png", ".webp", ".ktx2"),
}


def asset_kind(url: str) -> str | None:
    u = url.lower().split("?", 1)[0]
    if "favicon" in u:
        return None
    for kind, exts in ASSET_EXTS.items():
        if u.endswith(exts):
            return kind
    return None


def classify(assets: dict, img: dict) -> tuple[str, list[str]]:
    """Three-tier visual floor + garish suspect flag. Never a continuous score.

    The screenshot channels (colours, edges) decide the tier; asset counts are recorded
    for the report but do not rescue a blank page (requested ≠ rendered).
    """
    notes: list[str] = []
    if img["distinct_colors"] < FLOOR_COLORS and img["edge_density"] < FLOOR_EDGE:
        tier = "sub-floor"
        notes.append(f"empty frame: colors={img['distinct_colors']}<{FLOOR_COLORS}, "
                     f"edge={img['edge_density']}<{FLOOR_EDGE}")
    elif img["distinct_colors"] >= ANCHOR_COLORS and img["edge_density"] >= ANCHOR_EDGE:
        tier = "anchor-class"
    else:
        tier = "normal"
    if img["colourfulness"] > GARISH_COLOUR and img["edge_density"] < GARISH_EDGE \
            and img["dark_frac"] > GARISH_DARK:
        notes.append(f"GARISH SUSPECT (advisory, single-sample): colourful={img['colourfulness']}, "
                     f"edge={img['edge_density']}, dark={img['dark_frac']}")
    return tier, notes


# Pixel stats computed by the browser itself from a compositor screenshot (base64 JPEG).
# Same decode pattern as games/tools/check.py — the venv has no Pillow. JPEG ringing
# slightly inflates colour counts, immaterial for the questions asked here.
VISUAL_STATS_JS = """async (b64) => {
  const W = 400, H = 225;
  const blob = await (await fetch('data:image/jpeg;base64,' + b64)).blob();
  const bmp = await createImageBitmap(blob);
  const c = document.createElement('canvas');
  c.width = W; c.height = H;
  const ctx = c.getContext('2d', {willReadFrequently: true});
  ctx.drawImage(bmp, 0, 0, W, H);
  bmp.close();
  const d = ctx.getImageData(0, 0, W, H).data;
  const n = W * H;
  const lumas = new Float32Array(n);
  const bins = new Set();
  let rgMean = 0, ybMean = 0, dark = 0, groundSum = 0, groundN = 0;
  for (let i = 0; i < n; i++) {
    const r = d[i * 4], g = d[i * 4 + 1], b = d[i * 4 + 2];
    const l = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    lumas[i] = l;
    rgMean += r - g; ybMean += 0.5 * (r + g) - b;
    if (l < 10) dark++;
    if ((i / W | 0) >= 90) { groundSum += l; groundN++; }  // lower 60% band: ground, not sky
    bins.add((r >> 4) + ',' + (g >> 4) + ',' + (b >> 4));
  }
  rgMean /= n; ybMean /= n;
  let rgVar = 0, ybVar = 0;
  for (let i = 0; i < n; i++) {
    const r = d[i * 4], g = d[i * 4 + 1], b = d[i * 4 + 2];
    rgVar += (r - g - rgMean) ** 2; ybVar += (0.5 * (r + g) - b - ybMean) ** 2;
  }
  const colourful = Math.sqrt(rgVar / n + ybVar / n) + 0.3 * Math.sqrt(rgMean ** 2 + ybMean ** 2);
  const sorted = Float32Array.from(lumas).sort();
  let edges = 0;
  for (let i = 0; i < n - W - 1; i++) {
    if (i % W === W - 1) continue;
    if (Math.abs(lumas[i] - lumas[i + 1]) > 32 || Math.abs(lumas[i] - lumas[i + W]) > 32) edges++;
  }
  return {
    luma_mean: +(sorted.reduce((a, x) => a + x, 0) / n).toFixed(1),
    luma_p50: +sorted[n >> 1].toFixed(1),
    luma_p95: +sorted[(n * 0.95) | 0].toFixed(1),
    ground_luma: +(groundSum / groundN).toFixed(1),
    dark_frac: +(dark / n).toFixed(3),
    colourfulness: +colourful.toFixed(1),
    distinct_colors: bins.size,
    edge_density: +(edges / n).toFixed(3),
  };
}"""
