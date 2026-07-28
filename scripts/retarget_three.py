#!/usr/bin/env python3
"""Retarget every suite prompt from three.js r128-via-CDN to the vendored r185 + importmap stack.

    .venv/bin/python scripts/retarget_three.py            # dry run, prints a diff summary
    .venv/bin/python scripts/retarget_three.py --apply     # write the files
    .venv/bin/python scripts/retarget_three.py --diff card_roguelike   # full diff for one suite

What it changes, and why (P1-7 of the audit):

  * The HTML skeleton in `prompts[].text` told models to load
    `three.js/r128/three.min.js` from cdnjs plus `three@0.128.0/examples/js/` loaders from
    jsdelivr. That build is from 2021, `examples/js/` was deleted upstream at r148, the UMD
    build itself was deleted at r161, and both URLs are third-party — a CDN blip landed in
    the results as a model failure. One suite's URL was mangled
    (`three.js/r128/three.js/r128/three.min.js`) and had presumably never resolved at all.
  * `system_constraints` repeated the same instruction in different words, and in five suites
    added "Do NOT use APIs added after r128", which contradicted nothing the model could check.
    The stack is now stated once, with the version and the available module paths spelled out.

What it deliberately does NOT change:

  * `criteria` — those are re-read from suite.json when a run is judged, so editing them would
    silently change what already-generated code is measured against. Prompts are safe to edit:
    `EvalTask.prompt` is a copy taken at creation, so in-flight runs keep the text they were given.
  * The 16 suites with no three.js in them (DOM/Canvas-2D games, and the two on
    arena-2d-engine.js, which never used three). Nothing to retarget.

Idempotent: re-running finds nothing to do. Bump THREE_VERSION here after vendoring a new
three, re-run with --apply, then re-run scripts/verify_three_stack.py.
"""

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUITES = ROOT / "benchmarks"

THREE_VERSION = "185"
BOOT = "/assets/_shared/arena-boot.js"
ENGINE = "/assets/_shared/arena-engine.js"

IMPORTMAP = """<script type="importmap">
{"imports": {"three": "/assets/_shared/three/build/three.module.min.js",
             "three/addons/": "/assets/_shared/three/jsm/"}}
</script>"""

# The two module openers. The engine one goes through arena-boot (which publishes window.THREE
# and window.Arena and only then returns); the plain one needs no engine at all.
OPEN_ENGINE = f"""{IMPORTMAP}
<script type="module">
import {{ THREE, Arena }} from '{BOOT}';
// THREE (r{THREE_VERSION}), Arena, window.THREE and window.Arena are all ready on this line."""

OPEN_PLAIN = f"""{IMPORTMAP}
<script type="module">
import * as THREE from 'three';
// Addons, if you need them: import {{ OrbitControls }} from 'three/addons/controls/OrbitControls.js';"""

STACK_MARKER = "THREE.JS STACK — three.js r"
STACK_BLOCK = f"""
THREE.JS STACK — three.js r{THREE_VERSION}, served from this host. The sandbox has NO internet access:
- Declare this importmap in <head> or before your module script, then import from the bare names:
    <script type="importmap">
    {{"imports": {{"three": "/assets/_shared/three/build/three.module.min.js",
                 "three/addons/": "/assets/_shared/three/jsm/"}}}}
    </script>
  Addons then import as `three/addons/<path>`, e.g.
  `import {{ EffectComposer }} from 'three/addons/postprocessing/EffectComposer.js'`. The whole
  examples/jsm tree is available (loaders, controls, postprocessing, objects, math, ...).
- Do NOT fetch three.js — or anything else — from a CDN; the request will fail. `examples/js/` UMD
  loaders no longer exist upstream; there is no non-module three.min.js to <script src> either.
- r{THREE_VERSION} API notes: no `THREE.Geometry` (use `BufferGeometry`); lighting is physically
  correct with no legacy mode, so light intensities differ from r128; `renderer.outputColorSpace` /
  `THREE.SRGBColorSpace` replace `outputEncoding` / `sRGBEncoding`; `CapsuleGeometry`,
  `BatchedMesh` and TSL are available.
- `<script type="module">` is module-scoped and deferred: your functions are NOT globals, so inline
  `onclick="foo()"` will not find them — use `addEventListener`, or assign `window.foo = foo`.
  Set `window.__arena_state` explicitly (a bare `__arena_state = {{}}` will not be visible)."""

# ── system_constraints line rewrites. (matcher, replacement) — anchored on the exact rules found
# in the suites, so anything reworded later stops matching and gets reported instead of mangled.
ENGINE_RULE = (
    f"Load the engine with `import {{ THREE, Arena }} from '{BOOT}'` inside a "
    f'`<script type="module">`, after declaring the importmap (see THREE.JS STACK below) — '
    f"arena-boot.js loads three.js r{THREE_VERSION} and then {ENGINE} for you, so window.THREE and "
    "window.Arena both exist on the line after the import. This is the PRE-PROVIDED base engine; "
    "DO NOT rewrite its functionality."
)
SC_RULES: list[tuple[re.Pattern, str]] = [
    # 58 suites: "1. Include <script src="/assets/_shared/arena-engine.js"></script>[ — tail]"
    (re.compile(r'Include <script src="' + re.escape(ENGINE) + r'"></script>[^\n]*'), ENGINE_RULE),
    # 5 suites: the r128-via-CDN rule
    (re.compile(r"Build with Three\.js r128 via CDN \([^)]*\)[^\n]*"),
     f"Build with the three.js r{THREE_VERSION} bundled with this host (see THREE.JS STACK below); "
     f"GLTFLoader and DRACOLoader come attached to `THREE` by arena-boot.js."),
    # ez_solar_orbits
    (re.compile(r"using Three\.js via CDN \(([^)]*)\)"),
     f"using the bundled three.js r{THREE_VERSION} (see THREE.JS STACK below) (\\1)"),
    # ez_bouncing_balls
    (re.compile(r"You MAY use Three\.js via CDN or plain Canvas 2D — your choice\."),
     f"You MAY use the bundled three.js r{THREE_VERSION} (see THREE.JS STACK below) or plain "
     "Canvas 2D — your choice."),
]

SCRIPT_SRC = re.compile(r'^\s*<script[^>]*\bsrc=["\']([^"\']+)["\'][^>]*>\s*</script>\s*$', re.I)
BARE_SCRIPT = re.compile(r"^\s*<script\s*>\s*$", re.I)
THREE_CDN = re.compile(r"(cdnjs\.cloudflare\.com|cdn\.jsdelivr\.net|unpkg\.com).*three", re.I)


def retarget_prompt(text: str) -> tuple[str, str | None]:
    """Rewrite the r128 <script src> skeleton in one prompt. Returns (text, what_changed)."""
    if BOOT in text:
        return text, None                                    # already retargeted
    lines = text.split("\n")
    srcs = [i for i, ln in enumerate(lines) if SCRIPT_SRC.match(ln)]
    if not srcs:
        return text, None
    urls = [SCRIPT_SRC.match(lines[i]).group(1) for i in srcs]
    if not any(THREE_CDN.search(u) for u in urls):
        return text, None

    # The tags must be one contiguous run followed by the bare <script> that holds the game code;
    # anything else is a shape this script was not written for and must be looked at by hand.
    if srcs != list(range(srcs[0], srcs[-1] + 1)):
        return text, "SKIPPED: <script src> tags are not contiguous"
    after = srcs[-1] + 1
    if after >= len(lines) or not BARE_SCRIPT.match(lines[after]):
        return text, f"SKIPPED: expected a bare <script> after the src tags, got {lines[after]!r}"

    uses_engine = any(u == ENGINE for u in urls)
    unknown = [u for u in urls if u != ENGINE and not THREE_CDN.search(u)]
    if unknown:
        return text, f"SKIPPED: unrecognised script src {unknown}"

    lines[srcs[0]: after + 1] = (OPEN_ENGINE if uses_engine else OPEN_PLAIN).split("\n")
    kind = "engine" if uses_engine else "plain three"
    return "\n".join(lines), f"skeleton → importmap + module ({kind}, replaced {len(urls)} tags)"


def retarget_constraints(sc: str) -> tuple[str, list[str]]:
    """Rewrite the stack rules in one system_constraints block and append the stack description."""
    notes = []
    for pat, repl in SC_RULES:
        sc, n = pat.subn(repl, sc)
        if n:
            notes.append(f"rule rewritten ({pat.pattern[:38]}…) ×{n}")
    if STACK_MARKER not in sc:
        sc = sc.rstrip("\n") + "\n" + STACK_BLOCK
        notes.append("appended THREE.JS STACK block")
    return sc, notes


def uses_three(suite: dict) -> bool:
    """True if anything in this suite refers to three.js. 2D/DOM suites are left alone."""
    blob = (suite.get("system_constraints") or "") + "".join(p.get("text", "") for p in suite.get("prompts", []))
    return bool(re.search(r"three\.js|THREE\.|arena-engine\.js|arena-boot\.js", blob, re.I))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    ap.add_argument("--diff", metavar="SUITE", help="print the full text diff for one suite")
    args = ap.parse_args()

    changed = skipped = untouched = 0
    for path in sorted(SUITES.glob("*/suite.json")):
        name = path.parent.name
        raw = path.read_text()
        suite = json.loads(raw)
        if not uses_three(suite):
            untouched += 1
            continue

        notes: list[str] = []
        for prompt in suite.get("prompts", []):
            new, note = retarget_prompt(prompt.get("text", ""))
            if note and note.startswith("SKIPPED"):
                notes.append(f"prompt {prompt['id']}: {note}")
                skipped += 1
                continue
            if note:
                prompt["text"] = new
                notes.append(f"prompt {prompt['id']}: {note}")
        sc = suite.get("system_constraints")
        if sc:
            suite["system_constraints"], sc_notes = retarget_constraints(sc)
            notes += sc_notes

        if not notes:
            untouched += 1
            continue
        changed += 1
        print(f"\n{name}")
        for n in notes:
            print(f"  {'!! ' if 'SKIPPED' in n else '   '}{n}")

        # Keep whatever trailing-newline convention the file already had, so the diff stays
        # confined to the text that was actually retargeted.
        out = json.dumps(suite, indent=2, ensure_ascii=False) + ("\n" if raw.endswith("\n") else "")
        if args.diff == name:
            print("\n".join(difflib.unified_diff(
                raw.split("\n"), out.split("\n"), fromfile=f"{name}/old", tofile=f"{name}/new", lineterm="")))
        if args.apply:
            path.write_text(out)

    verb = "rewrote" if args.apply else "would rewrite"
    print(f"\n{verb} {changed} suite(s); {untouched} needed nothing; {skipped} prompt(s) skipped")
    if not args.apply:
        print("dry run — re-run with --apply to write")
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
