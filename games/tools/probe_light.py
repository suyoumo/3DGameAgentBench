"""One-off: report the live lighting state of a page, so "the frame looks dark" becomes a number.

Not part of the gate. Kept because "is this dark because of the art or because of a bug?" is a
question that comes up once per game, and answering it by reading light intensities and a rendered
pixel takes seconds where reasoning about ACES and N.L takes half an hour and can still be wrong.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]

PROBE = """() => {
  const e = window.__smoke_engine || window.__engine || window.__game?.engine;
  if (!e) return {error: 'no engine on window'};
  const out = {
    exposure: e.renderer.toneMappingExposure,
    toneMapping: e.renderer.toneMapping,
    outputColorSpace: e.renderer.outputColorSpace,
    shadowsEnabled: e.renderer.shadowMap.enabled,
    shadowType: e.renderer.shadowMap.type,
    lights: [],
    envIntensity: e.scene.environmentIntensity ?? null,
    hasEnv: !!e.scene.environment,
    background: e.scene.background ? (e.scene.background.isColor
      ? '#' + e.scene.background.getHexString() : e.scene.background.type) : null,
    fog: e.scene.fog ? {color: '#' + e.scene.fog.color.getHexString(),
                        near: e.scene.fog.near, far: e.scene.fog.far} : null,
  };
  e.scene.traverse((o) => {
    if (!o.isLight) return;
    out.lights.push({
      type: o.type, intensity: o.intensity,
      color: '#' + o.color.getHexString(),
      ground: o.groundColor ? '#' + o.groundColor.getHexString() : undefined,
      pos: o.position ? [+o.position.x.toFixed(1), +o.position.y.toFixed(1), +o.position.z.toFixed(1)] : null,
      castShadow: o.castShadow,
      shadowCam: o.shadow?.camera ? {
        left: o.shadow.camera.left, right: o.shadow.camera.right,
        top: o.shadow.camera.top, bottom: o.shadow.camera.bottom,
        near: o.shadow.camera.near, far: o.shadow.camera.far,
      } : null,
      bias: o.shadow?.bias, normalBias: o.shadow?.normalBias, radius: o.shadow?.radius,
    });
  });
  const sky = window.__smoke_sky || window.__game?.sky;
  if (sky) {
    out.sky = {hour: sky.hour, nightFactor: +sky.nightFactor.toFixed(3),
               sunDir: [+sky.sunDirection.x.toFixed(3), +sky.sunDirection.y.toFixed(3),
                        +sky.sunDirection.z.toFixed(3)]};
    const u = sky.mesh.material.uniforms;
    out.sky.uniforms = {turbidity: +u.turbidity.value.toFixed(2),
                        rayleigh: +u.rayleigh.value.toFixed(2),
                        mie: +u.mieCoefficient.value.toFixed(4),
                        cloudCoverage: u.cloudCoverage.value,
                        showSunDisc: u.showSunDisc?.value};
  }
  // Materials of the largest few meshes: albedo is half the answer to "why is it dark".
  const meshes = [];
  e.scene.traverse((o) => {
    if (!o.isMesh || o.name === 'sky') return;
    const m = Array.isArray(o.material) ? o.material[0] : o.material;
    meshes.push({name: o.name || o.type, mat: m?.type,
                 color: m?.color ? '#' + m.color.getHexString() : null,
                 rough: m?.roughness, metal: m?.metalness,
                 map: m?.map ? (m.map.colorSpace || 'unset') : null,
                 recv: o.receiveShadow, cast: o.castShadow,
                 visible: o.visible, count: o.count ?? 1});
  });
  out.meshes = meshes.slice(0, 14);
  out.meshCount = meshes.length;
  return out;
}"""


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8800/games/engine/_smoke/"
    settle = int(sys.argv[2]) if len(sys.argv) > 2 else 7000
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=[
            "--use-gl=angle", "--enable-unsafe-swiftshader",
            "--autoplay-policy=no-user-gesture-required",
        ])
        pg = b.new_page(viewport={"width": 1600, "height": 900})
        pg.goto(url, wait_until="load", timeout=60_000)
        pg.wait_for_timeout(settle)
        print(json.dumps(pg.evaluate(PROBE), indent=2))
        b.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
