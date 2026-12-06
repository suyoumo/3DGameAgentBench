"""Portable model-run discovery and shared fail-closed verdict helpers for HardBench-Core."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


def safe_dir_name(name: str) -> str:
    raw = str(name or "x")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).lstrip(".")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "x"
    if len(cleaned) > 48 or cleaned != raw:
        digest = hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:8]
        return f"{cleaned[:48]}_{digest}"
    return cleaned


def resolve_model_dirs(root: Path, model_name: str) -> list[Path]:
    """Return existing deduplicated model subdirectories matching raw or `_safe` name."""
    cands: list[Path] = []
    for name in (model_name, safe_dir_name(model_name)):
        p = root / name
        if p.is_dir() and p not in cands:
            cands.append(p)
    return cands


def _score_html_candidate(hp: Path) -> tuple[int, int, int, int]:
    s = hp.as_posix()
    m_cp = re.search(r"cp0*(\d+)", s)
    cp_num = int(m_cp.group(1)) if m_cp else -1
    return (
        cp_num,
        1 if hp.name == "index.html" else 0,
        1 if "/dist/" in s else 0,
        len(s),
    )


def discover_model_entries(runs_dir: Path, model_name: str | None = None) -> dict[str, str]:
    """Discover highest-checkpoint index.html per task_id under `runs_dir`.

    Supports both flat (`<runs_dir>/<task_id>/.../index.html`) and grouped
    (`<runs_dir>/<group>/<model>/<task_id>/.../index.html` or
    `<runs_dir>/<model>/<task_id>/.../index.html`) directory layouts.
    """
    entries: dict[str, list[Path]] = {}
    task_pat = re.compile(r"^[TU]\d{3}$")
    if not runs_dir.is_dir():
        return {}

    def _collect_under(parent: Path) -> None:
        for child in sorted(parent.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            if task_pat.match(child.name):
                htmls = sorted(child.rglob("index.html")) or sorted(child.rglob("*.html"))
                if htmls:
                    entries.setdefault(child.name, []).extend(htmls)

    # 1. Flat layout: <runs_dir>/<task_id>/...
    _collect_under(runs_dir)

    # 2. Model-scoped layout: <runs_dir>/<model>/<task_id>/... (or <runs_dir>/<model>/<group>/<task_id>/...)
    if model_name and (runs_dir / model_name).is_dir():
        model_root = runs_dir / model_name
        _collect_under(model_root)
        for sub in sorted(model_root.iterdir()):
            if sub.is_dir() and not sub.name.startswith(".") and not task_pat.match(sub.name):
                _collect_under(sub)
        return {tid: str(max(cands, key=_score_html_candidate)) for tid, cands in sorted(entries.items())}

    # 3. Grouped layout: <runs_dir>/<group>/<model>/<task_id>/... or <runs_dir>/<group>/<task_id>/...
    group_dirs = [
        gdir
        for gdir in sorted(runs_dir.iterdir())
        if gdir.is_dir() and not gdir.name.startswith(".") and not task_pat.match(gdir.name)
    ]
    if model_name:
        matched_group_model = [gdir / model_name for gdir in group_dirs if (gdir / model_name).is_dir()]
        for mdir in matched_group_model:
            _collect_under(mdir)
    else:
        for gdir in group_dirs:
            for sub in sorted(gdir.iterdir()):
                if sub.is_dir() and not sub.name.startswith("."):
                    if task_pat.match(sub.name):
                        htmls = sorted(sub.rglob("index.html")) or sorted(sub.rglob("*.html"))
                        if htmls:
                            entries.setdefault(sub.name, []).extend(htmls)
                    else:
                        _collect_under(sub)

    return {tid: str(max(cands, key=_score_html_candidate)) for tid, cands in sorted(entries.items())}


def inject_model_entries(
    items: list[dict[str, Any]],
    model_name: str,
    entries: dict[str, str],
) -> int:
    """Inject discovered entry HTML paths into atom items in memory for `model_name`."""
    injected = 0
    for it in items:
        tid = it.get("task_id")
        if tid and tid in entries:
            models_map = it.setdefault("models", {})
            if isinstance(models_map, dict):
                models_map[model_name] = entries[tid]
                injected += 1
    return injected


def is_valid_route_a_verdict(rec: dict[str, Any]) -> str:
    """Fail-closed validator for Route A v5.x and Hybrid v2 verdict records."""
    st = rec.get("status")
    if st not in {"PASS", "FAIL"}:
        return "UNKNOWN"
    slots = rec.get("slots") or []
    if not slots:
        return "UNKNOWN"
    if st == "FAIL":
        valid_fail = [
            s
            for s in slots
            if s.get("status") == "FAIL"
            and s.get("precondition_verified") is True
            and str(s.get("confidence") or "").strip().lower() == "high"
            and bool(str(s.get("reasoning") or "").strip())
        ]
        if len(slots) == 2:
            return "FAIL" if len(valid_fail) == 2 else "UNKNOWN"
        if len(slots) == 3:
            all_fail = all(
                s.get("status") == "FAIL"
                and s.get("precondition_verified") is True
                and bool(str(s.get("reasoning") or "").strip())
                for s in slots
            )
            has_high = any(str(s.get("confidence") or "").strip().lower() == "high" for s in slots)
            all_hm = all(str(s.get("confidence") or "").strip().lower() in {"high", "medium"} for s in slots)
            return "FAIL" if (all_fail and has_high and all_hm) else "UNKNOWN"
        return "UNKNOWN"
    # PASS (aligned with _is_hard_pv_blocker in cartographer.py / build_5model_final_report.py)
    has_blocker = any(
        s.get("status") == "FAIL"
        or (s.get("precondition_verified") is False and s.get("evidence_complete") is not False)
        for s in slots
    )
    if has_blocker:
        return "UNKNOWN"
    valid_pass = [
        s
        for s in slots
        if s.get("status") == "PASS"
        and s.get("precondition_verified") is True
        and str(s.get("confidence") or "").strip().lower() in {"high", "medium"}
        and bool(str(s.get("reasoning") or "").strip())
    ]
    if len(slots) == 2:
        return "PASS" if len(valid_pass) == 2 else "UNKNOWN"
    if len(slots) == 3:
        has_high = any(str(s.get("confidence") or "").strip().lower() == "high" for s in valid_pass)
        return "PASS" if (len(valid_pass) >= 2 and has_high) else "UNKNOWN"
    return "UNKNOWN"


def is_valid_legacy_verdict(rec: dict[str, Any]) -> str:
    """Strict fail-closed validator for Legacy visual_hybrid / pure_visual / state_geom_v2 records."""
    st = rec.get("status")
    if st not in {"PASS", "FAIL"}:
        return "UNKNOWN"
    if st == "FAIL":
        if rec.get("used_precondition_hook") is True:
            return "UNKNOWN"
        if str(rec.get("explorer_status") or "").strip().upper() in {"UNKNOWN", "FAIL"}:
            return "UNKNOWN"
    slots = rec.get("slots") or []
    if len(slots) == 3:
        sts = [s.get("status") for s in slots]
        if "PASS" in sts and "FAIL" in sts:
            return "UNKNOWN"
        if st == "FAIL" and sts.count("FAIL") < 3:
            return "UNKNOWN"
        if any(s.get("precondition_verified") is False for s in slots):
            return "UNKNOWN"
    elif len(slots) == 2:
        sts = [s.get("status") for s in slots]
        if sts != [st, st]:
            return "UNKNOWN"
        if any(s.get("precondition_verified") is False for s in slots):
            return "UNKNOWN"
    if st == "FAIL" and slots:
        fail_slots = [s for s in slots if s.get("status") == "FAIL"]
        if not fail_slots or any(str(s.get("confidence") or "").strip().lower() != "high" for s in fail_slots):
            return "UNKNOWN"
    return st


def load_decided_atoms_from_dirs(
    dirs: list[Path],
    model_name: str,
    *,
    legacy_mode: bool = False,
) -> set[tuple[str, str]]:
    """Return `(task_id, atom_id)` pairs already decisively PASS/FAIL in prior stage directories."""
    decided: set[tuple[str, str]] = set()
    validator = is_valid_legacy_verdict if legacy_mode else is_valid_route_a_verdict
    for root in dirs:
        for mdir in resolve_model_dirs(root, model_name):
            for rf in mdir.rglob("result.json"):
                if any(part.startswith("_archive") or part.endswith(".fp_audit_bak") for part in rf.parts):
                    continue
                try:
                    rec = json.loads(rf.read_text(encoding="utf-8"))
                except Exception:
                    continue
                tid = rec.get("task_id")
                aid = rec.get("atom_id")
                if tid and aid and validator(rec) in {"PASS", "FAIL"}:
                    decided.add((str(tid), str(aid)))
    return decided
