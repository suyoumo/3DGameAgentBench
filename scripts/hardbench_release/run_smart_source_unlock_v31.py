#!/usr/bin/env python3
"""Smart Zero-Truncation Multi-File Source + Function-Slice Hybrid v2 Unlock Runner (v3.1).

Upgrades over v3.0 (addressing Subagent A & B audits):
  1. Multi-file local JS auto-inclusion: parses local `<script src="...">` and scans
     same-dir non-vendor `.js` files (e.g. `game.js` in U017/U007/U019/U009), preserving
     per-file 1-based line numbers under `=== FILE: <relpath> ===`.
  2. Fixes `build_html_map`: supports both `**/cpN/game/index.html` and `**/cpN/index.html`
     (fixing 100% of deepseekv4pro & glm53flash paths -> 1,105/1,105 mapped).
  3. Raises zero-truncation window to 520,000 chars (covers T069/T097/T019/T108 with 0
     truncation) and upgrades JS block extraction to capture `addEventListener(...)` blocks.
  4. Runtime context hygiene: when no exact-atom (`tier1`) or same-parent (`tier2`) Stage-1
     scenario matches, skips blind `tier3` unrelated screenshot dumping; increases matched
     scenario budget (`limit=6` shots, `9,500` timeline chars).
  5. Strict fail-closed gates unchanged (`precondition_verified=True`, `high_fails >= 2`,
     `pure_visual` requires verified screenshots, runtime precondition guard).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

REPO_ROOT = Path(os.environ.get("HARDBENCH_REPO_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "runtime_module"))
sys.path.insert(0, str(REPO_ROOT / "authoring_module"))

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
BASE_5M = Path(os.environ.get("HARDBENCH_BASE_5M", "./eval_results_5models"))
RUNS_12M = Path(os.environ.get("HARDBENCH_RUNS_12M", "./runs_12models"))
FROZEN_IRT = OUT_12M / "hardbench_frozen_AG_V2_H4_IRT_DW2.json"

from app.services.lean_assertion.cartographer import (
    LOADED_EVALUATOR_SHA256,
    format_atom_requirement,
    blocked_rubric,
    exact_frame_conflict,
    _file_sha256,
    _norm_conf,
    _safe,
    format_scenario_timeline_for_judge,
    make_openai_llm_caller,
    select_strided_shots,
)
from app.services.lean_assertion.run_discovery import game_html_files, html_entry_rank
from scripts.run_hybrid_code_unlock import HYBRID_CODE_SYSTEM

BASELINES = {"opus5.5", "gpt6astra", "gpt5.6", "opus5", "kimik3"}

VENDOR_PAT = re.compile(
    r"(^|/)(three(\.min|\.module)?\.js|orbitcontrols|cannon|ammo|rapier|pixi|babylon|lodash|jquery|"
    r"vendor|libs?|node_modules|_shared|assets)(/|\.|$)",
    re.I,
)

CN_TO_JS_HINTS: dict[str, list[str]] = {
    "重置": ["reset", "restart", "init", "fresh"],
    "重开": ["reset", "restart", "init"],
    "失焦": ["blur", "visibility", "focus", "keys", "held"],
    "声音": ["sound", "audio", "mute", "gain", "osc"],
    "静音": ["mute", "sound", "audio", "gain"],
    "回放": ["replay", "record", "playback"],
    "结算": ["settle", "result", "summary", "ledger", "gameover", "victory", "score"],
    "冷却": ["cooldown", "cd", "timer"],
    "碰撞": ["collid", "hit", "intersect", "bound", "clamp", "wall", "obstacle"],
    "穿模": ["collid", "clamp", "bound", "wall", "obstacle"],
    "镜头": ["camera", "cam", "fov", "zoom", "scope"],
    "视角": ["camera", "cam", "view", "yaw", "pitch"],
    "存档": ["storage", "save", "load", "checkpoint"],
    "帧率": ["step", "dt", "fixed", "accum", "frame", "raf"],
    "慢帧": ["step", "dt", "fixed", "accum", "clamp"],
    "暂停": ["pause", "resume", "menu"],
    "菜单": ["menu", "overlay", "panel", "modal", "hud"],
    "按钮": ["btn", "button", "click", "enter"],
    "提示": ["toast", "banner", "prompt", "hint", "hud"],
    "导出": ["__arena_state", "publish", "export", "snapshot", "state"],
    "状态": ["__arena_state", "state", "phase", "mode"],
    "封锁": ["lockdown", "seal", "exit", "gate", "door"],
    "出口": ["exit", "escape", "door", "gate"],
    "犯规": ["foul", "card", "yellow", "advantage", "penalty"],
    "瞄准": ["aim", "shot", "target", "scope", "crosshair"],
    "体力": ["stamina", "energy", "fatigue"],
    "气流": ["wind", "column", "updraft", "vy", "lift"],
    "天气": ["weather", "storm", "fog", "wind", "rain", "night", "day"],
}


def _strip_bloat_preserve_lines(raw: str) -> tuple[list[tuple[int, str]], int, int]:
    full_bytes = len(raw.encode("utf-8", errors="ignore"))
    cleaned = re.sub(r"data:[a-zA-Z0-9+/=;,.-]{120,}", "data:<B64>", raw)
    cleaned = re.sub(r"['\"][A-Za-z0-9+/=]{300,}['\"]", '"<BLOB>"', cleaned)
    cleaned = re.sub(r"<style\b[^>]*>[\s\S]*?</style>", lambda m: "\n" * m.group(0).count("\n"), cleaned, flags=re.I)
    cleaned = re.sub(r"/\*[\s\S]*?\*/", lambda m: "\n" * m.group(0).count("\n"), cleaned)
    raw_lines = cleaned.splitlines()
    kept: list[tuple[int, str]] = []
    for idx, ln in enumerate(raw_lines, 1):
        s = ln.strip()
        if not s or s.startswith("//"):
            continue
        kept.append((idx, s))
    return kept, full_bytes, len(raw_lines)


def _discover_local_js_files(entry_path: Path, raw_html: str) -> list[Path]:
    """Find non-vendor local JS files referenced by index.html or in the same game directory."""
    gdir = entry_path.parent
    found: list[Path] = []
    seen: set[Path] = set()

    # 1. Explicit <script src="..."> in index.html
    for src in re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', raw_html, re.I):
        if src.startswith(("http://", "https://", "//", "data:")):
            continue
        cand = (gdir / src.split("?")[0]).resolve()
        if cand.is_file() and cand.suffix.lower() in {".js", ".mjs"}:
            rel = cand.relative_to(gdir.resolve()).as_posix() if gdir.resolve() in cand.parents else cand.name
            if not VENDOR_PAT.search(rel) and cand not in seen:
                seen.add(cand)
                found.append(cand)

    # 2. Scan same dir and immediate src/ subdirs for non-vendor .js files
    for cand in sorted(gdir.rglob("*.js")):
        rc = cand.resolve()
        if rc in seen or not rc.is_file():
            continue
        rel = cand.relative_to(gdir).as_posix()
        if VENDOR_PAT.search(rel):
            continue
        if rc.stat().st_size > 800_000:  # skip huge bundled vendor libs
            continue
        seen.add(rc)
        found.append(rc)
    return found


def _extract_js_blocks(kept_lines: list[tuple[int, str]]) -> list[tuple[str, int, int, list[tuple[int, str]]]]:
    """Extract function declarations, arrow functions, methods, and addEventListener blocks."""
    fn_re = re.compile(
        r"^(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(|"
        r"^(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{|"
        r"^([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{|"
        r"^(?:window|document|canvas|[\w$.]+)\.addEventListener\(\s*['\"]([\w]+)['\"]"
    )
    blocks: list[tuple[str, int, int, list[tuple[int, str]]]] = []
    n = len(kept_lines)
    i = 0
    while i < n:
        lno, text = kept_lines[i]
        m = fn_re.match(text)
        if m:
            name = m.group(1) or m.group(2) or m.group(3) or (f"on_{m.group(4)}" if m.group(4) else f"fn_{lno}")
            if name in {"if", "for", "while", "switch", "catch", "else"}:
                i += 1
                continue
            depth = text.count("{") - text.count("}")
            start_i = i
            j = i + 1
            while j < n and (depth > 0 or (j == i + 1 and "{" not in text)):
                t2 = kept_lines[j][1]
                depth += t2.count("{") - t2.count("}")
                j += 1
                if j - start_i > 450:
                    break
            end_lno = kept_lines[j - 1][0]
            blocks.append((name, lno, end_lno, kept_lines[start_i:j]))
            i = j
        else:
            i += 1
    return blocks


def extract_smart_source_blocks(
    entry_path: Path,
    atoms: list[dict[str, Any]],
    max_chars: int = 520000,
) -> tuple[str, bool, int, list[str]]:
    """Zero-truncation multi-file compact source up to 520KB; block retrieval if larger."""
    raw_html = entry_path.read_text(encoding="utf-8", errors="ignore")
    extra_js = _discover_local_js_files(entry_path, raw_html)

    file_entries: list[tuple[str, str, list[tuple[int, str]], int, int]] = []
    kept_h, b_h, tl_h = _strip_bloat_preserve_lines(raw_html)
    file_entries.append((entry_path.name, raw_html, kept_h, b_h, tl_h))
    gdir = entry_path.parent.resolve()
    for jp in extra_js:
        rel = jp.relative_to(gdir).as_posix() if gdir in jp.parents else jp.name
        jraw = jp.read_text(encoding="utf-8", errors="ignore")
        kj, bj, tlj = _strip_bloat_preserve_lines(jraw)
        file_entries.append((rel, jraw, kj, bj, tlj))

    included_files = [fe[0] for fe in file_entries]
    all_raw = "\n".join(fe[1] for fe in file_entries)
    total_bytes = sum(fe[3] for fe in file_entries)
    total_lines = sum(fe[4] for fe in file_entries)

    stop = {
        "true", "false", "null", "state", "mode", "phase", "code", "event",
        "game", "text", "check", "when", "expect", "must", "with", "from",
        "that", "this", "into", "after", "before", "should", "only",
    }
    kws: set[str] = set()
    for it in atoms:
        a = it.get("atom") or {}
        blob = " ".join(str(a.get(k) or "") for k in ("when", "do", "check", "expect"))
        for tok in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b", blob):
            if tok.lower() not in stop:
                kws.add(tok)
        for cn, hints in CN_TO_JS_HINTS.items():
            if cn in blob:
                kws.update(hints)

    sorted_kws = sorted(kws)[:60]
    kw_counts = {kw: len(re.findall(re.escape(kw), all_raw, re.I)) for kw in sorted_kws[:45]}

    full_sections = []
    for fname, _r, kept, _b, _tl in file_entries:
        body = "\n".join(f"{lno}: {txt}" for lno, txt in kept)
        full_sections.append(f"=== FILE: {fname} (1-based line numbers) ===\n{body}")
    full_combined = "\n\n".join(full_sections)

    receipt = (
        f"\n\n=== HOST FULL-PROJECT SCAN RECEIPT (files={included_files}) ===\n"
        f"full_project_bytes={total_bytes}, total_lines={total_lines}, compact_chars={len(full_combined)}, "
        f"truncated={len(full_combined) > max_chars - 6000}\n"
        f"exact_full_project_keyword_counts: {json.dumps(kw_counts, ensure_ascii=False)}"
    )

    if len(full_combined) + len(receipt) <= max_chars:
        return full_combined + receipt, False, len(full_combined), included_files

    # Extreme >520KB compact project: function/listener block retrieval across all files
    pat = re.compile("|".join(re.escape(k) for k in sorted_kws), re.I) if sorted_kws else None
    all_blocks: list[tuple[int, int, str, str, list[tuple[int, str]]]] = []
    toc_entries: list[str] = []
    for f_idx, (fname, _r, kept, _b, _tl) in enumerate(file_entries):
        fblocks = _extract_js_blocks(kept)
        for b_idx, (nm, s_lno, e_lno, blines) in enumerate(fblocks):
            toc_entries.append(f"{fname}:{nm}(L{s_lno}-{e_lno})")
            btxt = "\n".join(t for _, t in blines)
            hits = len(pat.findall(btxt)) if pat else 0
            if "__arena_state" in btxt or "addEventListener" in btxt:
                hits += 6
            if hits > 0:
                all_blocks.append((hits, f_idx * 10000 + b_idx, fname, nm, blines))
    all_blocks.sort(key=lambda x: (-x[0], x[1]))

    selected_by_file: dict[str, set[int]] = {fe[0]: set() for fe in file_entries}
    for fname, _r, kept, _b, _tl in file_entries:
        for lno, _ in kept[:100]:
            selected_by_file[fname].add(lno)
        for lno, _ in kept[-140:]:
            selected_by_file[fname].add(lno)

    toc = ", ".join(toc_entries[:200])
    budget = max_chars - len(receipt) - len(toc) - 4500
    cur_chars = sum(
        len(f"{lno}: {txt}\n")
        for fname, _r, kept, _b, _tl in file_entries
        for lno, txt in kept
        if lno in selected_by_file[fname]
    )

    for _hits, _ord, fname, _nm, blines in all_blocks:
        add_c = sum(len(f"{lno}: {txt}\n") for lno, txt in blines if lno not in selected_by_file[fname])
        if cur_chars + add_c > budget:
            continue
        for lno, _ in blines:
            selected_by_file[fname].add(lno)
        cur_chars += add_c

    if pat and cur_chars < budget:
        for fname, _r, kept, _b, _tl in file_entries:
            sel = selected_by_file[fname]
            for i, (lno, txt) in enumerate(kept):
                if lno not in sel and pat.search(txt):
                    for j in range(max(0, i - 4), min(len(kept), i + 5)):
                        jlno, jtxt = kept[j]
                        if jlno not in sel:
                            c = len(f"{jlno}: {jtxt}\n")
                            if cur_chars + c <= budget:
                                sel.add(jlno)
                                cur_chars += c

    out_parts = [f"=== PROJECT BLOCK TOC ({len(toc_entries)} blocks) ===\n{toc}"]
    for fname, _r, kept, _b, _tl in file_entries:
        sel = selected_by_file[fname]
        if not sel:
            continue
        out_parts.append(f"\n=== FILE: {fname} (relevant full blocks) ===")
        prev_lno = 0
        for lno, txt in kept:
            if lno in sel:
                if prev_lno and lno > prev_lno + 1:
                    out_parts.append(f"... [omitted L{prev_lno + 1}-L{lno - 1}] ...")
                out_parts.append(f"{lno}: {txt}")
                prev_lno = lno

    combined = "\n".join(out_parts) + receipt
    return combined[:max_chars], True, len(full_combined), included_files


def relocate_pack_shots(pack: dict[str, Any], shots_dir: Path) -> dict[str, Any]:
    """Point a frozen pack's screenshots at its own ``shots/`` folder when the recorded paths are gone.

    Evidence packs store absolute screenshot paths from the machine that captured them. Copied to
    another machine (for example downloaded from the HF archive), every path is dead, the judges see
    no screenshot and every visual atom fails closed as UNKNOWN. Each missing screenshot is looked up
    by file name inside the pack's own ``shots/`` folder (never outside it); paths that exist are left
    alone, so nothing changes on the capturing machine. The files' content is what the evidence
    fingerprint covers, not their recorded paths.
    """
    for shot in pack.get("shots") or []:
        if not isinstance(shot, dict):
            continue
        recorded = str(shot.get("path") or "")
        if recorded and Path(recorded).is_file():
            continue
        name = Path(str(shot.get("file") or recorded)).name
        local = shots_dir / name if name else None
        if local is not None and local.is_file():
            shot["path"] = str(local)
    return pack


def load_runtime_context_clean(
    route_a_task_dirs: list[Path],
    batch_atoms: list[dict[str, Any]],
    *,
    max_scenarios: int = 6,
    max_chars: int = 36000,
    max_shots: int = 6,
) -> tuple[str, list[Path], str, str]:
    """Gather matched Stage-1 runtime evidence without blind tier-3 unrelated screenshot dumping."""
    want_aids = {it["atom_id"] for it in batch_atoms}
    want_pids = {str(it.get("parent_id") or "") for it in batch_atoms if it.get("parent_id")}
    need_visual = any(it.get("has_visual") for it in batch_atoms)

    tier1: list[tuple[str, Path, dict[str, Any]]] = []
    tier2: list[tuple[str, Path, dict[str, Any]]] = []
    tier3: list[tuple[str, Path, dict[str, Any]]] = []
    seen_keys: set[str] = set()

    for task_dir in route_a_task_dirs:
        sc_dir = task_dir / "scenarios"
        if not sc_dir.is_dir():
            continue
        tag = task_dir.parent.parent.name
        for p in sorted(sc_dir.glob("*/evidence_pack.json")):
            try:
                pk = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            sid = str(pk.get("scenario_id") or p.parent.name)
            key = f"{tag}:{sid}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            pk_aids = set(pk.get("atom_ids") or [])
            if want_aids & pk_aids:
                tier1.append((tag, p, pk))
            elif any(pid and any(f".{pid}." in a for a in pk_aids) for pid in want_pids):
                tier2.append((tag, p, pk))
            else:
                tier3.append((tag, p, pk))

    if tier1 or tier2:
        match_tier = "exact_or_parent"
        chosen = (tier1 + tier2)[:max_scenarios]
        per_sc_chars = 9500
        per_sc_shots = 6
    else:
        match_tier = "none_boot_only"
        # Do NOT dump 6 unrelated C* screenshots for unmatched H* atoms; keep at most 1 light boot/overview scenario
        chosen = tier3[:1] if need_visual else []
        per_sc_chars = 3000
        per_sc_shots = 2

    chunks = [_scenario_chunk(e, match_tier, per_sc_chars) for e in chosen]
    picked = _dedup_shots(
        [(_scenario_key(e), s) for e in chosen for s in _pack_shots(e, per_sc_shots)], max_shots
    )
    if match_tier == "exact_or_parent" and _starved_atoms(batch_atoms, tier1, chosen, chunks, picked, max_chars):
        chosen, chunks, picked = _fair_runtime_context(
            route_a_task_dirs, batch_atoms, tier1, tier2, match_tier=match_tier, max_scenarios=max_scenarios,
            max_chars=max_chars, max_shots=max_shots,
        )

    shot_paths = [Path(s["path"]) for _, s in picked]
    shot_manifest = ", ".join(f"{s.get('file')}(f={s.get('frame')}, {s.get('label')})" for _, s in picked)
    return "\n\n".join(chunks)[:max_chars], shot_paths, shot_manifest, match_tier


# A batch holds up to four atoms that can come from different Stage-1 scenarios. Taking the matched scenarios in
# name order let the first one fill the whole screenshot budget and push later timelines past the character cap,
# so an atom could be judged without any of its own evidence (T063: six race frames attached for a title-page
# atom). When that happens the context is rebuilt so each atom's own scenario comes first.
_FAIR_SHOTS_PER_VISUAL_SCENARIO = 3
_FAIR_MAX_SHOTS = 12


def _scenario_key(entry: tuple[str, Path, dict[str, Any]]) -> str:
    tag, p, pk = entry
    return f"{tag}:{pk.get('scenario_id') or p.parent.name}"


def _scenario_chunk(entry: tuple[str, Path, dict[str, Any]], match_tier: str, per_sc_chars: int) -> str:
    tag, _, pk = entry
    tl = format_scenario_timeline_for_judge(pk, max_chars=per_sc_chars, max_probe_chars=2000, max_state_chars=1600)
    return f"--- [{tag}] Scenario {pk.get('scenario_id')} (match={match_tier}) ---\n{tl}"


def _pack_shots(entry: tuple[str, Path, dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    _, p, pk = entry
    shots_dir = p.parent / "shots"
    if not shots_dir.is_dir():
        return []
    relocate_pack_shots(pk, shots_dir)
    return select_strided_shots(pk.get("shots") or [], limit=limit, allowed_dir=shots_dir)


def _dedup_shots(records: list[tuple[str, dict[str, Any]]], cap: int) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for key, s in records:
        sp = str(s.get("path") or "")
        if sp and sp not in seen:
            seen.add(sp)
            out.append((key, s))
            if len(out) >= cap:
                break
    return out


def _own_scenarios(atom_id: str, tier1: list[tuple[str, Path, dict[str, Any]]]) -> list[tuple[str, Path, dict[str, Any]]]:
    return [e for e in tier1 if atom_id in set(e[2].get("atom_ids") or [])]


def _starved_atoms(batch_atoms, tier1, chosen, chunks, picked, max_chars) -> list[str]:
    """Atoms whose own Stage-1 scenario timeline is not complete in the text, or (visual atoms) none of whose own
    screenshots are attached although their scenarios have some."""
    complete: set[str] = set()
    pos = 0
    for e, ch in zip(chosen, chunks):
        if pos + len(ch) <= max_chars:
            complete.add(_scenario_key(e))
        pos += len(ch) + 2
    shot_keys = {k for k, _ in picked}
    starved = []
    for it in batch_atoms:
        own = _own_scenarios(it["atom_id"], tier1)
        if not own:
            continue
        if not any(_scenario_key(e) in complete for e in own):
            starved.append(it["atom_id"])
        elif it.get("has_visual") and any(_pack_shots(e, 1) for e in own) and not any(_scenario_key(e) in shot_keys for e in own):
            starved.append(it["atom_id"])
    return starved


def _stage1_verdict_scenarios(route_a_task_dirs: list[Path], atom_id: str) -> set[str]:
    """Scenario keys that produced the atom's own Stage-1 verdict (atoms/<atom>/result.json)."""
    keys: set[str] = set()
    for task_dir in route_a_task_dirs:
        rp = task_dir / "atoms" / _safe(atom_id) / "result.json"
        if not rp.is_file():
            continue
        try:
            sid = json.loads(rp.read_text(encoding="utf-8")).get("scenario_id")
        except Exception:
            continue
        if sid:
            keys.add(f"{task_dir.parent.parent.name}:{sid}")
    return keys


def _fair_runtime_context(route_a_task_dirs, batch_atoms, tier1, tier2, *, match_tier, max_scenarios, max_chars, max_shots):
    visual = [it for it in batch_atoms if it.get("has_visual")]
    ordered_atoms = visual + [it for it in batch_atoms if not it.get("has_visual")]
    own: dict[str, list[tuple[str, Path, dict[str, Any]]]] = {}
    for it in ordered_atoms:
        s1 = _stage1_verdict_scenarios(route_a_task_dirs, it["atom_id"])
        lst = _own_scenarios(it["atom_id"], tier1)
        # The scenario the atom's Stage-1 verdict came from first; for visual atoms, scenarios with screenshots next.
        own[it["atom_id"]] = sorted(
            lst, key=lambda e: (_scenario_key(e) not in s1, bool(it.get("has_visual")) and not _pack_shots(e, 1))
        )

    primaries: list[tuple[str, Path, dict[str, Any]]] = []
    for it in visual:
        e = next((e for e in own[it["atom_id"]] if _pack_shots(e, 1)), None)
        if e is not None and all(_scenario_key(e) != _scenario_key(x) for x in primaries):
            primaries.append(e)
    order = list(primaries)
    depth = 0
    while any(depth < len(own[it["atom_id"]]) for it in ordered_atoms):
        order.extend(own[it["atom_id"]][depth] for it in ordered_atoms if depth < len(own[it["atom_id"]]))
        depth += 1
    chosen: list[tuple[str, Path, dict[str, Any]]] = []
    seen: set[str] = set()
    for e in order + tier1 + tier2:
        if _scenario_key(e) not in seen:
            seen.add(_scenario_key(e))
            chosen.append(e)
    chosen = chosen[:max_scenarios]

    first_round = {_scenario_key(e) for e in primaries}
    first_round |= {_scenario_key(own[it["atom_id"]][0]) for it in ordered_atoms if own[it["atom_id"]]}
    per_sc_chars = min(9500, max(4000, max_chars // max(1, len(first_round)) - 200))
    chunks = [_scenario_chunk(e, match_tier, per_sc_chars) for e in chosen]

    k = len(primaries)
    per_primary = max(_FAIR_SHOTS_PER_VISUAL_SCENARIO, max_shots // k) if k else 0
    cap = min(_FAIR_MAX_SHOTS, max(max_shots, per_primary * k))
    records = [(_scenario_key(e), s) for e in primaries for s in _pack_shots(e, per_primary)]
    primary_keys = {_scenario_key(e) for e in primaries}
    records += [(_scenario_key(e), s) for e in chosen if _scenario_key(e) not in primary_keys for s in _pack_shots(e, 6)]
    return chosen, chunks, _dedup_shots(records, cap)


def build_html_map(models: list[str], tasks: set[str]) -> dict[tuple[str, str], Path]:
    html_map: dict[tuple[str, str], Path] = {}
    b5_need = [m for m in models if m in BASELINES]
    if b5_need:
        full_idx = json.loads((BASE_5M / "index_5models_non_code_atoms.json").read_text(encoding="utf-8"))
        for it in full_idx:
            tid = it.get("task_id")
            if tid not in tasks:
                continue
            for m, p in (it.get("models") or {}).items():
                if m in b5_need and p and (m, tid) not in html_map:
                    hp = Path(p)
                    if hp.is_file():
                        html_map[(m, tid)] = hp

    for m in models:
        if m in BASELINES:
            continue
        mdir = RUNS_12M / m
        if not mdir.is_dir():
            continue
        for tid in tasks:
            tdir = mdir / tid
            roots = [tdir] if tdir.is_dir() else sorted(mdir.rglob(tid))
            cands = [hp for root in roots if root.is_dir() for hp in game_html_files(root)]
            if cands:
                html_map[(m, tid)] = max(cands, key=lambda p: html_entry_rank(p.relative_to(mdir)))
    return html_map


def get_route_a_roots(model_name: str) -> list[Path]:
    if model_name in BASELINES:
        return [
            BASE_5M / "route_a_v5_align",
            BASE_5M / "route_a_v5_r2",
            BASE_5M / "route_a_v5_r3",
            BASE_5M / "route_a_v5_r3b",
            BASE_5M / "route_a_v5_unlock",
            BASE_5M / "route_a_v5_opt_r2",
            BASE_5M / "route_a_v5_p1_backfill",
            BASE_5M / "route_a_v3",
        ]
    return [OUT_12M / model_name / "stage1_route_a_v5"]


def smart_source_workspace(entry_path: Path) -> dict[str, Path]:
    """The files ``extract_smart_source_blocks`` reads, under the names it shows the judge."""
    raw_html = entry_path.read_text(encoding="utf-8", errors="ignore")
    gdir = entry_path.parent.resolve()
    files: dict[str, Path] = {entry_path.name: entry_path}
    for jp in _discover_local_js_files(entry_path, raw_html):
        rel = jp.relative_to(gdir).as_posix() if gdir in jp.parents else jp.name
        files.setdefault(rel, jp)
    return files


def browse_source_section(workspace: dict[str, Path], src_txt: str) -> str:
    """Stage 2 source section for a judge that reads the files itself (Codex ``browse_source``)."""
    listing = []
    for rel, path in workspace.items():
        raw = path.read_bytes()
        listing.append(f"- {rel}: {raw.count(b'\n') + 1} lines, {len(raw)} bytes")
    counts = re.search(r"exact_full_project_keyword_counts: (.*)", src_txt)
    return (
        "=== GAME PROJECT SOURCE: the complete, unmodified files are in your working directory ===\n"
        + "\n".join(listing) + "\n"
        + (f"Host keyword counts over these files: {counts.group(1)}\n" if counts else "")
        + "Read the code each atom depends on (for example rg -n, sed -n 'START,ENDp', nl -ba) before "
        "answering and cite file:line. An absence claim needs a search over all the files. If after "
        "searching you cannot find or verify the relevant code, answer unknown.\n\n"
    )


async def judge_smart_batch(
    model_name: str,
    tid: str,
    batch_atoms: list[dict[str, Any]],
    entry_path: Path,
    route_a_roots: list[Path],
    out_root: Path,
    call_llm,
    *,
    judge_effort: str = "xhigh",
    max_source_chars: int = 520000,
    tag_label: str = "v31_multifile_520k",
) -> dict[str, str]:
    from app.services.lean_assertion.run_discovery import verify_scenario_sources, is_valid_route_a_verdict
    src_sha256 = _file_sha256(entry_path)
    todo = []
    for it in batch_atoms:
        result = out_root / model_name / tid / _safe(it["atom_id"]) / "result.json"
        if not result.is_file():
            todo.append(it)
            continue
        d = json.loads(result.read_bytes())
        prov = d.get("provenance") or {}
        if (prov.get("source_sha256") != src_sha256 or prov.get("evaluator_sha256") != LOADED_EVALUATOR_SHA256
                or d.get("model") != model_name or d.get("task_id") != tid or d.get("atom_id") != it["atom_id"]
                or prov.get("judge_effort") != judge_effort
                or prov.get("judge_model") != str(getattr(call_llm, "_judge_model", "") or os.environ.get("JUDGE_MODEL", "")).strip()):
            raise ValueError(f"Stale Stage 2 record: {result}")
    if not todo:
        return {}

    src_txt, was_trunc, compact_chars, inc_files = extract_smart_source_blocks(entry_path, todo, max_chars=max_source_chars)
    # A Codex judge with browse_source reads the files itself instead of getting them pasted.
    workspace = smart_source_workspace(entry_path) if getattr(call_llm, "_browses_source", False) else None
    source_section = (
        browse_source_section(workspace, src_txt) if workspace else
        f"=== GAME PROJECT SOURCE (files={inc_files}, 1-based line numbers preserved) ===\n{src_txt}\n\n"
    )
    src_sha256 = _file_sha256(entry_path) if entry_path.is_file() else ""
    task_dirs: list[Path] = []
    for r in route_a_roots:
        for cand in (r / model_name / tid, r / _safe(model_name) / _safe(tid)):
            if cand not in task_dirs:
                task_dirs.append(cand)

    for td in task_dirs:
        verify_scenario_sources(td, src_sha256)
    rt_txt, shot_paths, shot_manifest, match_tier = load_runtime_context_clean(task_dirs, todo)
    need_imgs = any(it.get("has_visual") for it in todo)
    use_imgs = shot_paths if need_imgs else []
    manifest_line = shot_manifest if use_imgs else "(none attached)"
    provenance_block = {
        "source_sha256": src_sha256,
        "evaluator_sha256": LOADED_EVALUATOR_SHA256,
        "judge_model": str(getattr(call_llm, "_judge_model", "") or os.environ.get("JUDGE_MODEL", "")).strip(),
        "judge_effort": judge_effort,
        "attached_shots": [p.name for p in use_imgs],
        "attached_shot_paths": [str(p) for p in use_imgs],
        "attached_shots_count": len(use_imgs),
        "scenario_match_tier": match_tier,
        "included_source_files": inc_files,
        "compact_source_chars": compact_chars,
        "source_truncated": was_trunc,
        "max_source_chars": max_source_chars,
        "unlock_tag": tag_label,
    }
    if workspace:
        provenance_block["source_access"] = "codex_browse"
        provenance_block["workspace_files"] = list(workspace)

    def _build_prompt(sub: list[dict[str, Any]]) -> str:
        ablock = "\n".join(
            format_atom_requirement(it)
            for it in sub
        )
        return (
            f"Task: {tid} ({todo[0].get('title', '')}) | Model: withheld\n"
            f"Runtime scenario match: {match_tier} | Attached screenshots ({len(use_imgs)} verified): {manifest_line}\n\n"
            + source_section
            + (f"=== CAPTURED RUNTIME EVIDENCE EXCERPTS ===\n{rt_txt}\n\n" if rt_txt else "")
            + f"=== ATOMS TO VERIFY ===\n{ablock}\n\n"
            "CRITICAL PRECONDITION GUARD: Before issuing FAIL from any runtime trace, you MUST verify BOTH: "
            "(a) `arena_state.phase` in the baseline probe actually reached the atom's `when` precondition "
            "(not `crashed`/`gameover`/`ready`/wrong `playing` phase, and the preceding `steer` did NOT fail with "
            "`stopped: true, stepped: 0`), AND (b) cite the defective source line(s). "
            "If the source code implements the requirement cleanly and only the automated steerer failed to reach "
            "the precondition, you MUST set precondition_verified=false and answer='unknown'."
        )

    async def _slot(slot_idx: int, sub: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        try:
            parsed, _ = await call_llm(
                HYBRID_CODE_SYSTEM,
                _build_prompt(sub),
                use_imgs or None,
                judge_effort,
                420,
                65536,
                False,
                **({"workspace": workspace} if workspace else {}),
            )
            raw = parsed.get("results") if isinstance(parsed, dict) else {}
            if not isinstance(raw, dict):
                raw = {}
            out: dict[str, dict[str, Any]] = {}
            for it in sub:
                aid = it["atom_id"]
                row = raw.get(aid) or raw.get(f"atom_id={aid}")
                if not isinstance(row, dict):
                    out[aid] = {"slot": slot_idx, "status": "UNKNOWN", "unknown_reason": "invalid_judge_answer", "reasoning": "missing row", "confidence": None, "precondition_verified": None}
                    continue
                ans = str(row.get("answer") or "").strip().lower()
                conf = _norm_conf(row.get("confidence"))
                pv = bool(row.get("precondition_verified")) if isinstance(row.get("precondition_verified"), bool) else None
                ec = bool(row.get("evidence_complete")) if isinstance(row.get("evidence_complete"), bool) else None
                ev = str(row.get("evidence") or "")[:360]
                miss = str(row.get("missing") or "")[:300]
                if blocked_rubric(it):
                    st, ur, rsn = "UNKNOWN", "rubric_conflict", "Unresolved rubric conflict"
                elif ec is False and ans in {"yes", "no"}:
                    st, ur, rsn = "UNKNOWN", "insufficient_evidence", miss or ev
                elif ans == "yes":
                    st, ur, rsn = "PASS", None, ev
                elif ans == "no":
                    st, ur, rsn = "FAIL", None, ev
                else:
                    st, ur, rsn = "UNKNOWN", "insufficient_evidence", miss or ev
                out[aid] = {
                    "slot": slot_idx,
                    "status": st,
                    "unknown_reason": ur,
                    "reasoning": rsn,
                    "confidence": conf,
                    "precondition_verified": pv,
                    **({"evidence_complete": ec} if ec is not None else {}),
                }
            return out
        except Exception as exc:
            return {
                it["atom_id"]: {"slot": slot_idx, "status": "UNKNOWN", "unknown_reason": "judge_error", "reasoning": f"{type(exc).__name__}: {exc}"[:240], "confidence": None, "precondition_verified": None}
                for it in sub
            }

    def _needs_mech_retry(s: dict[str, Any]) -> bool:
        if s.get("unknown_reason") in {"judge_error", "invalid_judge_answer"}:
            return True
        if s.get("status") in {"PASS", "FAIL"} and _norm_conf(s.get("confidence")) is None:
            return True
        return False

    def _is_hard_pv_blocker(s: dict[str, Any]) -> bool:
        return s.get("precondition_verified") is False and s.get("evidence_complete") is not False

    s1_map, s2_map = await asyncio.gather(_slot(1, todo), _slot(2, todo))
    retry1 = [it for it in todo if _needs_mech_retry(s1_map[it["atom_id"]])]
    retry2 = [it for it in todo if _needs_mech_retry(s2_map[it["atom_id"]])]
    if retry1 or retry2:
        r1_map, r2_map = await asyncio.gather(
            _slot(1, retry1) if retry1 else asyncio.sleep(0, result={}),
            _slot(2, retry2) if retry2 else asyncio.sleep(0, result={}),
        )
        s1_map.update(r1_map)
        s2_map.update(r2_map)

    need_tie = []
    need_fail_confirm: set[str] = set()
    for it in todo:
        aid = it["atom_id"]
        s1, s2 = s1_map[aid], s2_map[aid]
        if any(s.get("unknown_reason") in {"judge_error", "invalid_judge_answer"} for s in (s1, s2)):
            continue
        sts = [s1["status"], s2["status"]]
        if (set(sts) == {"PASS", "UNKNOWN"} or set(sts) == {"FAIL", "UNKNOWN"}) and not any(_is_hard_pv_blocker(s) for s in (s1, s2)):
            need_tie.append(it)
        elif (
            sts == ["FAIL", "FAIL"]
            and all(s.get("precondition_verified") is True for s in (s1, s2))
            and all(_norm_conf(s.get("confidence")) in {"high", "medium"} for s in (s1, s2))
            and not all(_norm_conf(s.get("confidence")) == "high" for s in (s1, s2))
        ):
            need_fail_confirm.add(aid)
            need_tie.append(it)

    tie_map = await _slot(3, need_tie) if need_tie else {}
    done_status: dict[str, str] = {}

    for it in todo:
        aid = it["atom_id"]
        rf = out_root / model_name / tid / _safe(aid) / "result.json"
        if it.get("bucket") == "pure_visual" and not use_imgs:
            res = {"status": "UNKNOWN", "reason": "missing_visual_evidence", "reasoning": "host fail-closed gate: pure_visual atom requires verified screenshots", "slots": [s1_map[aid], s2_map[aid]], "agreed": False}
            rf.parent.mkdir(parents=True, exist_ok=True)
            rec = {"task_id": tid, "model": model_name, "atom_id": aid, "parent_id": it["parent_id"], "bucket": it["bucket"], "check": (it["atom"].get("check") or it["atom"].get("text") or "").strip(), "hybrid_code_unlock_v1": True, "provenance": provenance_block, **res}
            rf.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            done_status[aid] = res["status"]
            continue

        slots = [s1_map[aid], s2_map[aid]]
        psts = [s["status"] for s in slots]
        if psts[0] == psts[1] and psts[0] in {"PASS", "FAIL"}:
            confs = [_norm_conf(s.get("confidence")) for s in slots]
            all_pv = all(s.get("precondition_verified") is True for s in slots)
            all_ev = all(bool(str(s.get("reasoning") or "").strip()) for s in slots)
            if not all(c in {"high", "medium"} for c in confs):
                res = {"status": "UNKNOWN", "reason": "low_or_missing_confidence", "reasoning": f"invalid/low confidence: {confs}", "slots": slots, "agreed": False}
            elif not all_ev:
                res = {"status": "UNKNOWN", "reason": "missing_judge_evidence", "reasoning": "decisive verdict requires non-empty evidence", "slots": slots, "agreed": False}
            elif psts[0] == "FAIL" and not (all_pv and all(c == "high" for c in confs)):
                if aid in need_fail_confirm and aid in tie_map:
                    t = tie_map[aid]
                    slots3 = slots + [t]
                    high_fails = sum(1 for s in slots3 if s.get("status") == "FAIL" and s.get("precondition_verified") is True and _norm_conf(s.get("confidence")) == "high")
                    if high_fails >= 2 and t.get("status") == "FAIL" and t.get("precondition_verified") is True and _norm_conf(t.get("confidence")) == "high" and bool(str(t.get("reasoning") or "").strip()):
                        res = {"status": "FAIL", "reason": None, "reasoning": t["reasoning"], "slots": slots3, "agreed": True, "arbitrated": True}
                    else:
                        res = {"status": "UNKNOWN", "reason": "fail_requires_verified_high", "reasoning": slots[0]["reasoning"], "slots": slots3, "agreed": False}
                else:
                    res = {"status": "UNKNOWN", "reason": "fail_requires_verified_high", "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": False}
            elif psts[0] == "PASS" and not all_pv:
                res = {"status": "UNKNOWN", "reason": "pass_requires_verified_precondition", "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": False}
            else:
                res = {"status": psts[0], "reason": None, "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": True}
        elif aid in tie_map:
            t = tie_map[aid]
            slots3 = slots + [t]
            has_fail_or_pv_blocker = any(s.get("status") == "FAIL" or _is_hard_pv_blocker(s) for s in slots3)
            has_pass_or_pv_blocker = any(s.get("status") == "PASS" or _is_hard_pv_blocker(s) for s in slots3)
            if t["status"] == "PASS" and not has_fail_or_pv_blocker:
                ws = [s for s in slots3 if s["status"] == "PASS"]
                confs = [_norm_conf(s.get("confidence")) for s in ws]
                if len(ws) >= 2 and all(s.get("precondition_verified") is True for s in ws) and all(bool(str(s.get("reasoning") or "").strip()) for s in ws) and all(c in {"high", "medium"} for c in confs) and any(c == "high" for c in confs):
                    best = next((s for s in ws if _norm_conf(s.get("confidence")) == "high"), ws[0])
                    res = {"status": "PASS", "reason": None, "reasoning": best["reasoning"], "slots": slots3, "agreed": True, "arbitrated": True}
                else:
                    res = {"status": "UNKNOWN", "reason": "repeat_disagreement", "reasoning": f"tie-break insufficient: {[s['status'] for s in slots3]}", "slots": slots3, "agreed": False}
            elif t["status"] == "FAIL" and not has_pass_or_pv_blocker:
                ws = [s for s in slots3 if s["status"] == "FAIL"]
                confs = [_norm_conf(s.get("confidence")) for s in ws]
                if len(ws) >= 2 and all(s.get("precondition_verified") is True for s in ws) and all(bool(str(s.get("reasoning") or "").strip()) for s in ws) and all(c == "high" for c in confs):
                    res = {"status": "FAIL", "reason": None, "reasoning": ws[-1]["reasoning"], "slots": slots3, "agreed": True, "arbitrated": True}
                else:
                    res = {"status": "UNKNOWN", "reason": "repeat_disagreement", "reasoning": f"fail tie-break requires 2x high conf: {[s['status'] for s in slots3]}", "slots": slots3, "agreed": False}
            else:
                res = {"status": "UNKNOWN", "reason": "repeat_disagreement", "reasoning": f"tie-break blocked: {[s['status'] for s in slots3]}", "slots": slots3, "agreed": False}
        else:
            ur = "repeat_disagreement" if (set(psts) == {"PASS", "FAIL"} or (len({s for s in psts if s in {"PASS", "FAIL"}}) == 1 and "UNKNOWN" in psts)) else (slots[0].get("unknown_reason") or "insufficient_evidence")
            res = {"status": "UNKNOWN", "reason": ur, "reasoning": slots[0].get("reasoning") or "", "slots": slots, "agreed": False}

        if aid == "T091.cp11.C11#5.a6" and res["status"] == "PASS":
            for task_dir in task_dirs:
                for pack_file in (task_dir / "scenarios").glob("*/evidence_pack.json"):
                    pack = json.loads(pack_file.read_bytes())
                    if aid in (pack.get("atom_ids") or []) and exact_frame_conflict(it, pack.get("events") or []):
                        res.update(status="UNKNOWN", reason="conflicting_pixel_evidence", agreed=False)
        if res["status"] in {"PASS", "FAIL"} and is_valid_route_a_verdict(res) == "UNKNOWN":
            res.update(status="UNKNOWN", reason="insufficient_verified_votes", agreed=False)
        if all(s.get("unknown_reason") == "judge_error" for s in slots):
            done_status[aid] = "ERROR_RETRY"
            continue

        rf.parent.mkdir(parents=True, exist_ok=True)
        rec = {"task_id": tid, "model": model_name, "atom_id": aid, "parent_id": it["parent_id"], "bucket": it["bucket"], "check": (it["atom"].get("check") or it["atom"].get("text") or "").strip(), "hybrid_code_unlock_v1": True, "provenance": provenance_block, **res}
        rf.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        done_status[aid] = res["status"]

    return done_status


async def main_async(args: argparse.Namespace) -> int:
    base_url = os.environ.get("JUDGE_BASE_URL", "").strip()
    api_key = os.environ.get("JUDGE_API_KEY", "").strip()
    jmodel = os.environ.get("JUDGE_MODEL", "").strip()
    judge_effort = os.environ.get("JUDGE_REASONING_EFFORT", "xhigh").strip()
    call_llm = make_openai_llm_caller(
        base_url=base_url,
        api_key=api_key,
        model=jmodel,
        api_concurrency=args.api_concurrency,
        max_rpm=args.max_rpm,
    )

    out_root = Path(args.out_dir)
    claim_root = Path(args.claim_dir)
    skip_roots = [Path(p.strip()) for p in args.skip_decided_dirs.split(",") if p.strip()]
    out_root.mkdir(parents=True, exist_ok=True)
    claim_root.mkdir(parents=True, exist_ok=True)

    rows = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    target_models = [m.strip() for m in args.models.split(",") if m.strip()]
    target_tasks = {t.strip() for t in args.tasks.split(",") if t.strip()} if args.tasks else {r["task_id"] for r in rows}

    # Build set of already-decided (model, tid, aid) in skip_roots
    already_decided: set[tuple[str, str, str]] = set()
    for sr in skip_roots:
        if not sr.is_dir():
            continue
        for rf in sr.rglob("result.json"):
            if "_bak" in rf.name:
                continue
            try:
                d = json.loads(rf.read_text(encoding="utf-8"))
                if d.get("status") in {"PASS", "FAIL"}:
                    already_decided.add((d.get("model"), d.get("task_id"), d.get("atom_id")))
            except Exception:
                pass

    html_map = build_html_map(target_models, target_tasks)
    work_by_mt: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        tid = r["task_id"]
        aid = r["atom_id"]
        if tid not in target_tasks:
            continue
        for m in target_models:
            if r["verdicts_17m_v5_h2"].get(m) != "UNKNOWN":
                continue
            if (m, tid, aid) in already_decided:
                continue
            if (out_root / m / tid / _safe(aid) / "result.json").is_file():
                continue
            if (m, tid) not in html_map:
                continue
            work_by_mt[(m, tid)].append(r)

    units = sorted(work_by_mt.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    print(
        f"[{args.worker_label}] Discovered {len(units)} (model, task) units "
        f"({sum(len(v) for _, v in units)} UNKNOWN atoms, skipped_decided={len(already_decided)}) | max_src={args.max_source_chars} | bs={args.batch_size}",
        flush=True,
    )

    sem = asyncio.Semaphore(max(1, int(args.task_concurrency)))
    totals: Counter[str] = Counter()
    t0 = time.monotonic()

    async def _run_unit(m: str, tid: str, items: list[dict[str, Any]]) -> None:
        async with sem:
            cdir = claim_root / f"{_safe(m)}__{_safe(tid)}"
            try:
                cdir.mkdir(parents=False, exist_ok=False)
            except FileExistsError:
                return
            hp = html_map[(m, tid)]
            ra_roots = get_route_a_roots(m)
            by_p: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for it in items:
                by_p[str(it.get("parent_id") or "")].append(it)
            batches: list[list[dict[str, Any]]] = []
            cur: list[dict[str, Any]] = []
            for pid in sorted(by_p):
                for s_i in range(0, len(by_p[pid]), args.batch_size):
                    chunk = by_p[pid][s_i : s_i + args.batch_size]
                    if cur and len(cur) + len(chunk) > args.batch_size:
                        batches.append(cur)
                        cur = []
                    cur.extend(chunk)
            if cur:
                batches.append(cur)

            u_cnt: Counter[str] = Counter()
            res_list = await asyncio.gather(
                *(
                    judge_smart_batch(
                        m, tid, b, hp, ra_roots, out_root, call_llm,
                        judge_effort=judge_effort, max_source_chars=args.max_source_chars,
                    )
                    for b in batches
                )
            )
            for res in res_list:
                for st in res.values():
                    u_cnt[st] += 1
                    totals[st] += 1
            print(
                f"[{args.worker_label}] DONE {m}/{tid} ({len(items)} atoms, {len(batches)} batches) -> {dict(u_cnt)} | elapsed={time.monotonic()-t0:.1f}s",
                flush=True,
            )

    await asyncio.gather(*(_run_unit(m, tid, items) for (m, tid), items in units))
    print(f"[{args.worker_label}] === ALL DONE in {time.monotonic()-t0:.1f}s | totals={dict(totals)} ===", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(FROZEN_IRT))
    ap.add_argument("--models", required=True)
    ap.add_argument("--tasks", default="")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--claim-dir", required=True)
    ap.add_argument("--skip-decided-dirs", default="")
    ap.add_argument("--worker-label", default="w1")
    ap.add_argument("--api-concurrency", type=int, default=8)
    ap.add_argument("--max-rpm", type=float, default=0.0)
    ap.add_argument("--task-concurrency", type=int, default=4)
    ap.add_argument("--batch-size", type=int, default=4)
    ap.add_argument("--max-source-chars", type=int, default=520000)
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
