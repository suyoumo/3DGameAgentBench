#!/usr/bin/env python
"""Check whether a built game satisfies the instrumentation contract, and what it lacks.

This is a ROUTING probe, never a score. It answers three questions per artifact:

  state  -- is window.__arena_state readable data, and how many leaves does it expose?
  scene  -- can the Three.js scene be reached (window.__arena_scene, a window-level THREE,
            or a Scene constructed after an injection hook)?
  debug  -- is there a debug surface (snapshot / advanceTo / inspectScene) that lets an
            evaluator reach a mid-game state without playing there?

The measured gap this addresses: 59% of F1/F2 atoms are declined as
`precondition_unreachable` and 10% as `state_field_missing`, so the evaluator cannot even
attempt them. Reporting the gap per artifact turns "coverage is low" into "this build lacks
these three things", which is actionable for the task author without touching game quality.

    python scripts/check_instrumentation.py <index.html> [--json out.json]
"""
from __future__ import annotations

import argparse
import functools
import json
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

STATE_PROBE = r"""
(() => {
  const out = {present: false, kind: null, leaves: 0, top: [], error: null};
  let s;
  try { s = window.__arena_state; } catch (e) { out.error = 'threw: ' + e; return out; }
  if (s === undefined || s === null) { out.kind = typeof s; return out; }
  out.present = true;
  out.kind = Array.isArray(s) ? 'array' : typeof s;
  const names = [];
  const walk = (node, prefix, depth) => {
    if (depth > 4 || node === null || typeof node !== 'object') return;
    let keys; try { keys = Object.keys(node); } catch (e) { return; }
    for (const k of keys.slice(0, 120)) {
      let v; try { v = node[k]; } catch (e) { names.push(prefix + k + '(getter)'); continue; }
      if (v === null || typeof v !== 'object') {
        out.leaves++; names.push(prefix + k);
      } else if (Array.isArray(v)) {
        out.leaves++; names.push(prefix + k + '[]');
        if (v.length && typeof v[0] === 'object') walk(v[0], prefix + k + '[].', depth + 1);
      } else {
        walk(v, prefix + k + '.', depth + 1);
      }
    }
  };
  walk(s, '', 0);
  out.top = names.filter(n => !n.includes('.')).sort();
  out.all_names = names.sort();
  return out;
})()
"""

SCENE_PROBE = r"""
(() => {
  const out = {present: false, path: null, objects: 0, error: null};
  try {
    if (window.__arena_scene && window.__arena_scene.isScene) {
      out.present = true; out.path = 'window.__arena_scene'; out.objects = window.__arena_scene.children.length;
      return out;
    }
    if (window.THREE && window.THREE.Scene) { out.path = 'window.THREE'; }
    const seen = window.__arena_scenes;
    if (seen && seen.length) { out.present = true; out.path = 'constructor-hook'; out.objects = seen[0].children.length; return out; }
    out.error = 'no scene on window, no window.THREE, no Scene constructed after the hook';
  } catch (e) { out.error = String(e).slice(0, 160); }
  return out;
})()
"""

DEBUG_PROBE = r"""
(() => {
  const d = window.__arena_debug;
  const has = n => !!(d && typeof d[n] === 'function');
  return {present: !!d, snapshot: has('snapshot'), advanceTo: has('advanceTo'),
          inspectScene: has('inspectScene')};
})()
"""

# Installed before page scripts: remember any Scene constructed, so a build that simply creates
# one internally can still be measured.
SCENE_HOOK = r"""
(() => {
  const known = [];
  Object.defineProperty(window, '__arena_scenes', {value: known, configurable: true});
  const patch = (ns, name) => {
    if (!ns || typeof ns[name] !== 'function' || ns[name].__hooked) return;
    const Orig = ns[name];
    function Wrapped(...args) { const inst = new Orig(...args); if (inst && inst.isScene) known.push(inst); return inst; }
    Wrapped.prototype = Orig.prototype; Wrapped.__hooked = true;
    try { Object.defineProperty(ns, name, {value: Wrapped, configurable: true, writable: true}); } catch (e) {}
  };
  const tryPatch = () => { if (window.THREE) { patch(window.THREE, 'Scene'); clearInterval(timer); } };
  const timer = setInterval(tryPatch, 30);
  tryPatch();
  setTimeout(() => clearInterval(timer), 8000);
})();
"""


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, entry_directory=None, **kwargs):
        self.entry_directory = Path(entry_directory).resolve() if entry_directory else None
        super().__init__(*args, **kwargs)

    def translate_path(self, path):
        original = super().translate_path(path)
        requested = unquote(urlsplit(path).path)
        if self.entry_directory and requested.startswith("/assets/") and not Path(original).exists():
            assets = (self.entry_directory / "assets").resolve()
            bundled = (self.entry_directory / requested.lstrip("/")).resolve()
            if bundled.is_relative_to(assets) and bundled.is_file():
                return str(bundled)
        return original

    def log_message(self, *args):
        pass


def check(entry: Path, *, run_ms: int = 2500) -> dict:
    from playwright.sync_api import sync_playwright
    from app.config import browser_launch_args

    entry = entry.resolve()
    root = entry.parents[2] if len(entry.parents) > 2 else entry.parent
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        Handler, directory=str(root), entry_directory=str(entry.parent)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/{entry.relative_to(root).as_posix()}"
    report = {"entry": str(entry), "load": None, "state": None, "scene": None, "debug": None,
              "gap_notes": []}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=browser_launch_args())
            context = browser.new_context(viewport={"width": 1280, "height": 720})
            context.add_init_script(SCENE_HOOK)
            page = context.new_page()
            try:
                page.goto(url, wait_until="load", timeout=25000)
                report["load"] = "ok"
            except Exception as error:  # noqa: BLE001
                report["load"] = f"error: {error}"[:200]
            page.wait_for_timeout(run_ms)
            page.keyboard.press("Enter")
            page.wait_for_timeout(1200)
            report["state"] = page.evaluate(STATE_PROBE)
            report["scene"] = page.evaluate(SCENE_PROBE)
            report["debug"] = page.evaluate(DEBUG_PROBE)
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
    if report["load"] != "ok":
        report["gap_notes"].append("entry did not load; nothing else can be measured")
    if not (report["state"] or {}).get("present"):
        report["gap_notes"].append("state: no window.__arena_state (all state/event atoms unplannable)")
    elif (report["state"] or {}).get("leaves", 0) < 15:
        report["gap_notes"].append(
            f"state: only {report['state']['leaves']} readable leaves; atoms naming other quantities cannot be planned")
    if not (report["scene"] or {}).get("present"):
        report["gap_notes"].append("scene: Three.js scene unreachable (all geometry atoms unplannable)")
    if not (report["debug"] or {}).get("advanceTo"):
        report["gap_notes"].append("debug: no advanceTo (mid/deep-precondition atoms need free play)")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--run-ms", type=int, default=2500)
    args = parser.parse_args(argv)
    report = check(args.entry, run_ms=args.run_ms)
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if args.json:
        args.json.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
