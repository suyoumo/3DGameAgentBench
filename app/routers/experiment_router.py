"""Long-horizon change-experiment results (read-only surface).

run_change_experiment.py runs a change suite's multi-turn message sequence and
writes everything the UI needs per suite, outside the app DB:

  probe_longhorizon/artifacts/change_exp_<suite>/
    report.json      — per-checkpoint records (judge rows, score, git/diff) + trajectory
    cpK_index.html   — playable snapshot of the game as it stood AFTER round K
    cpK_prompt.md    — the exact prompt round K received

  sandbox/lh_change_<suite>/judge_cpK/   — judge evidence (verdict.json,
    scene_info.json, screenshots/) — already served by /judge-evidence/.

The app only reads these; experiments are launched offline (change_pool_runner).
The per-round snapshots reference /assets/... absolutely, so serving them from
this origin (see /lh-artifacts in app.main) makes every round playable, not
just the final workspace state under /sandbox/.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

from app.config import settings
from app.services.suite_runner import get_suite

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/experiments", tags=["experiments"])
# Artifact files (per-round game snapshots) live outside /api so they can be
# iframed/played directly; registered separately in app.main.
files_router = APIRouter(tags=["experiments"])

ARTIFACTS_DIR = Path(__file__).parent.parent.parent / "probe_longhorizon" / "artifacts"
EXP_PREFIX = "change_exp_"
SUITE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]+$")

# Preferred screenshot order inside a round's evidence strip; anything else sorts after.
_SHOT_ORDER = ["initial", "after_2s", "after_keyboard", "after_mouse", "after_wasd"]


def _exp_dir(suite_id: str) -> Path:
    return ARTIFACTS_DIR / f"{EXP_PREFIX}{suite_id}"


def _load_report(suite_id: str) -> dict | None:
    path = _exp_dir(suite_id) / "report.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        log.warning(f"Unreadable report.json for {suite_id}", exc_info=True)
        return None


def _status_of(report: dict) -> str:
    """completed = trajectory written (runner reached the end); aborted = a round
    exhausted its generation retries; running = anything else (partial report —
    the runner saves after every checkpoint)."""
    if any(c.get("chain_aborted") for c in report.get("checkpoints", [])):
        return "aborted"
    if report.get("trajectory") is not None:
        return "completed"
    return "running"


def _turn_messages(suite_id: str) -> dict[str, str]:
    """turn_id -> author-written user message, from suite.json (report.json only
    stores the turn's criteria bookkeeping, not the message text)."""
    suite = get_suite(suite_id) or {}
    for p in suite.get("prompts", []):
        if p.get("changes"):
            return {t.get("id"): t.get("message", "") for t in p["changes"]}
    return {}


def _criteria_descriptions(suite_id: str) -> dict[str, str]:
    suite = get_suite(suite_id) or {}
    out: dict[str, str] = {}
    for p in suite.get("prompts", []):
        for c in p.get("criteria", []) or []:
            if c.get("id"):
                out[c["id"]] = c.get("description", "")
    return out


def _score_list(report: dict) -> list[float | None]:
    return [(c.get("score") or {}).get("score") if c.get("score") else None
            for c in report.get("checkpoints", [])]


def _summary(suite_id: str, report: dict) -> dict:
    suite = get_suite(suite_id) or {}
    report_path = _exp_dir(suite_id) / "report.json"
    try:
        mtime = datetime.fromtimestamp(report_path.stat().st_mtime, tz=timezone.utc).isoformat()
    except OSError:
        mtime = None
    traj = report.get("trajectory")
    return {
        "suite_id": suite_id,
        "name": suite.get("name", suite_id),
        "harness": report.get("harness"),
        "judge_harness": report.get("judge_harness"),
        "task_id": report.get("task_id"),
        "run_id": report.get("run_id"),
        "status": _status_of(report),
        "n_turns": len(report.get("changes", [])),
        "n_checkpoints": len(report.get("checkpoints", [])),
        "turn_types": [t.get("type") for t in report.get("changes", [])],
        "per_checkpoint": _score_list(report),
        "trajectory": traj,
        "stalled": bool(traj and traj.get("stalled")) or any(
            c.get("stalled") for c in report.get("checkpoints", [])),
        "full_rewrites": (traj or {}).get("full_rewrites",
                                          sum(1 for c in report.get("checkpoints", [])
                                              if c.get("full_rewrite"))),
        "updated_at": mtime,
    }


@router.get("")
async def list_experiments():
    """Every change experiment that has produced a report, newest first."""
    out = []
    if not ARTIFACTS_DIR.exists():
        return out
    for d in sorted(ARTIFACTS_DIR.iterdir()):
        if not d.is_dir() or not d.name.startswith(EXP_PREFIX):
            continue
        suite_id = d.name[len(EXP_PREFIX):]
        report = _load_report(suite_id)
        if report is None:
            continue
        out.append(_summary(suite_id, report))
    out.sort(key=lambda e: e.get("updated_at") or "", reverse=True)
    return out


def _trim_judge_row(row: dict, new_ids: set, regression_ids: set, descriptions: dict) -> dict:
    cid = row.get("criterion_id", "")
    if cid.startswith("absent:"):
        group = "absence"
    elif cid in new_ids:
        group = "new"
    elif cid in regression_ids:
        group = "regression"
    else:
        group = None
    return {
        "criterion_id": cid,
        "description": descriptions.get(cid, ""),
        "group": group,
        "passed": row.get("passed"),
        "confidence": row.get("confidence"),
        "evidence_type": row.get("evidence_type"),
        "judge_reasoning": row.get("judge_reasoning"),
        "deterministic_verdict": row.get("deterministic_verdict"),
        "disputed": row.get("disputed"),
        "telemetry_mismatches": len(row.get("telemetry_mismatches") or []) or None,
    }


def _screenshots(task_id: str, cp: int) -> list[str]:
    """Judge evidence screenshots for round cp, as /judge-evidence URLs."""
    shots_dir = settings.sandbox_dir / task_id / f"judge_cp{cp}" / "screenshots"
    if not shots_dir.is_dir():
        return []

    def order(name: str) -> tuple[int, str]:
        stem = name[:-4] if name.endswith(".png") else name
        stem = stem.removeprefix(f"cp{cp}_")
        try:
            return (_SHOT_ORDER.index(stem), name)
        except ValueError:
            return (len(_SHOT_ORDER), name)

    names = sorted((f.name for f in shots_dir.iterdir()
                    if f.is_file() and f.suffix == ".png"), key=order)
    return [f"/judge-evidence/{task_id}/cp{cp}/screenshots/{n}" for n in names]


def _enrich_checkpoint(rec: dict, suite_id: str, task_id: str,
                       messages: dict, descriptions: dict) -> dict:
    cp = rec.get("checkpoint")
    new_ids = set(rec.get("new_ids") or [])
    regression_ids = set(rec.get("regression_ids") or [])

    attempts = rec.get("attempts") or []
    generation = {
        "attempts": len(attempts),
        "success": bool(attempts and attempts[-1].get("artifact_present")),
        "total_time_ms": sum(a.get("generation_time_ms") or 0 for a in attempts),
        "infra": next((a.get("infra") for a in reversed(attempts) if a.get("infra")), None),
    }
    smoke = rec.get("smoke") or {}

    prompt_md = _exp_dir(suite_id) / f"cp{cp}_prompt.md"

    return {
        "checkpoint": cp,
        "turn_id": rec.get("turn_id"),
        "turn_type": rec.get("turn_type"),
        "message": messages.get(rec.get("turn_id"), ""),
        "score": rec.get("score"),
        "judge_unmeasurable": rec.get("judge_unmeasurable"),
        "judge_summary": rec.get("judge_summary"),
        "judge": [_trim_judge_row(r, new_ids, regression_ids, descriptions)
                  for r in rec.get("judge") or []],
        "absence": [{"assertion_id": a.get("assertion_id"), "verdict": a.get("verdict"),
                     "reason": a.get("reason")} for a in rec.get("absence") or []],
        "new_ids": sorted(new_ids),
        "regression_ids": sorted(regression_ids),
        "generation": generation,
        "smoke": {"alive": smoke.get("alive"), "frames": smoke.get("frames"),
                  "draw_calls": smoke.get("draw_calls")} if smoke else None,
        "git_sha": rec.get("git_sha"),
        "diff_stat": rec.get("diff_stat"),
        "index_bytes": rec.get("index_bytes"),
        "index_similarity": rec.get("index_similarity"),
        "full_rewrite": rec.get("full_rewrite", False),
        "stalled": rec.get("stalled", False),
        "chain_aborted": rec.get("chain_aborted", False),
        "abort_reason": rec.get("abort_reason"),
        "artifact_url": _round_artifact_url(suite_id, cp, rec),
        "prompt_url": f"/lh-artifacts/{suite_id}/cp{cp}_prompt.md" if prompt_md.exists() else None,
        "evidence_base": f"/judge-evidence/{task_id}/cp{cp}",
        "screenshots": _screenshots(task_id, cp),
    }


@router.get("/{suite_id}")
async def get_experiment(suite_id: str):
    """Full per-round detail for one suite's change experiment."""
    if not SUITE_ID_RE.match(suite_id):
        raise HTTPException(400, "Invalid suite id")
    report = _load_report(suite_id)
    if report is None:
        raise HTTPException(404, f"No change experiment report for '{suite_id}'")

    task_id = report.get("task_id") or f"lh_change_{suite_id}"
    messages = _turn_messages(suite_id)
    descriptions = _criteria_descriptions(suite_id)

    turns = [{**t, "message": messages.get(t.get("id"), "")}
             for t in report.get("changes", [])]

    return {
        **_summary(suite_id, report),
        "turns": turns,
        "checkpoints": [_enrich_checkpoint(rec, suite_id, task_id, messages, descriptions)
                        for rec in report.get("checkpoints", [])],
        "final_sandbox_url": f"/sandbox/{task_id}/{report.get('run_id', 'ws')}/index.html",
        "git_log": report.get("git_log"),
    }


# ── Per-round game files, served from the experiment's git history ────────────
#
# The runner commits the whole workspace after every round (report.json records
# each round's git_sha) and ships the history as ws.bundle (older runs: a ws.git
# bare repo). Serving files with `git show <sha>:<path>` is the only correct way
# to play a MULTI-FILE game at round K: the flat cpK_index.html snapshot only
# captured index.html, and the live sandbox holds the FINAL round's siblings —
# mixing them would show round-K HTML driving round-N code.

GIT_CACHE_DIR = settings.data_dir / "lh_git_cache"
_GIT_ENV = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": os.environ.get("HOME", "/tmp")}
_clone_lock = asyncio.Lock()

ROUND_PATH_RE = re.compile(r"^[A-Za-z0-9_\-./ ]{1,300}$")

LH_MEDIA_TYPES = {
    ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
    ".css": "text/css", ".json": "application/json", ".md": "text/markdown; charset=utf-8",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml", ".webp": "image/webp",
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".wasm": "application/wasm",
    ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav", ".txt": "text/plain",
}


def _legacy_git_dir(suite_id: str) -> Path:
    return _exp_dir(suite_id) / "ws.git"


def _bundle_path(suite_id: str) -> Path:
    return _exp_dir(suite_id) / "ws.bundle"


def _has_git_history(suite_id: str) -> bool:
    return _legacy_git_dir(suite_id).is_dir() or _bundle_path(suite_id).exists()


def _round_artifact_url(suite_id: str, cp: int, rec: dict) -> str | None:
    if rec.get("git_sha") and _has_git_history(suite_id):
        return f"/lh-artifacts/{suite_id}/cp{cp}/index.html"
    # No commit for this round (e.g. generation aborted) — fall back to the flat
    # index.html snapshot, which is complete for single-file games.
    flat = _exp_dir(suite_id) / f"cp{cp}_index.html"
    return f"/lh-artifacts/{suite_id}/cp{cp}_index.html" if flat.exists() else None


async def _run_git(*args: str) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "git", *args, env=_GIT_ENV,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    return proc.returncode, out, err


async def _repo_dir(suite_id: str) -> Path | None:
    """Git dir holding the experiment's round commits.

    Prefers a legacy ws.git bare repo in place; otherwise clones ws.bundle into
    data/lh_git_cache/<suite>.git, re-cloning when the bundle changes (mtime
    stamp). Bundles are tiny; a clone is a one-off few-hundred-ms hit.
    """
    legacy = _legacy_git_dir(suite_id)
    if legacy.is_dir():
        return legacy
    bundle = _bundle_path(suite_id)
    if not bundle.exists():
        return None
    dest = GIT_CACHE_DIR / f"{suite_id}.git"
    stamp = dest / "bundle.mtime"
    try:
        mtime = str(int(bundle.stat().st_mtime))
    except OSError:
        return None
    async with _clone_lock:
        if dest.is_dir() and stamp.exists() and stamp.read_text() == mtime:
            return dest
        GIT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        code, _, err = await _run_git("clone", "--bare", "-q", str(bundle), str(dest))
        if code != 0:
            log.warning(f"git clone of {bundle} failed: {err.decode(errors='replace')[:300]}")
            return None
        stamp.write_text(mtime)
        return dest


def _round_sha(suite_id: str, cp: int) -> str | None:
    report = _load_report(suite_id)
    if not report:
        return None
    rec = next((c for c in report.get("checkpoints", []) if c.get("checkpoint") == cp), None)
    return (rec or {}).get("git_sha")


@files_router.get("/lh-artifacts/{suite_id}/cp{cp}/{path:path}")
async def serve_round_file(suite_id: str, cp: int, path: str):
    """Any file of the game exactly as it stood after round `cp` (git-backed)."""
    if not SUITE_ID_RE.match(suite_id) or not ROUND_PATH_RE.match(path) or ".." in path:
        return Response("Forbidden", status_code=403)
    sha = _round_sha(suite_id, cp)
    if not sha:
        return Response("No commit recorded for this round", status_code=404)
    repo = await _repo_dir(suite_id)
    if repo is None:
        return Response("No git history for this experiment", status_code=404)
    code, out, _ = await _run_git("--git-dir", str(repo), "show", f"{sha}:{path}")
    if code != 0:
        return Response("Not found", status_code=404)
    suffix = Path(path).suffix.lower()
    return Response(content=out,
                    media_type=LH_MEDIA_TYPES.get(suffix, "application/octet-stream"),
                    headers={"Cache-Control": "public, max-age=3600"})


_LH_FLAT_FILE_RE = re.compile(r"^(cp\d+_(index\.html|prompt\.md)|report\.json)$")


@files_router.get("/lh-artifacts/{suite_id}/{filename}")
async def serve_lh_artifact(suite_id: str, filename: str):
    """Flat per-round snapshot files written by the runner (single-file games /
    prompts / raw report)."""
    if not SUITE_ID_RE.match(suite_id) or not _LH_FLAT_FILE_RE.match(filename):
        return Response("Forbidden", status_code=403)
    target = _exp_dir(suite_id) / filename
    if not target.exists() or not target.is_file():
        return Response("Not found", status_code=404)
    media_types = {".html": "text/html", ".md": "text/markdown; charset=utf-8",
                   ".json": "application/json"}
    return FileResponse(str(target),
                        media_type=media_types.get(target.suffix.lower(), "application/octet-stream"))
