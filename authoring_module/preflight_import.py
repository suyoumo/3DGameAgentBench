"""Offline preflight for batch runs: format every game's prompts to JSON and
prove the import stage will pass before any lane is launched.

Replicates the passthrough import path exactly (scan -> recorded paths exist ->
effective prompts -> draft validation) with no model calls and no database, so
it finishes in seconds. The emitted report contains, per game and per round,
the exact prompt text the harness will send, plus a sha256 per round for
after-the-run diffing.

Usage:
    uv run --frozen python preflight_import.py <collection-root> <report.json>

Exit code 0 = every game imports cleanly; 1 = at least one game is invalid
(and the batch would fail at import for those games).
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from arena_authoring.services import authoring_batch, task_authoring
from arena_authoring.services.authoring_batch import (
    MIN_ROUNDS_PER_GAME,
    MAX_ROUNDS_PER_GAME,
)


def _blocking(payload_issues: list[dict]) -> list[dict]:
    # Mirror _create_source_draft: the 5..12 round_count advisory belongs to the
    # interactive authoring UI, not to scan-validated batch sources.
    return task_authoring.blocking_issues(
        [issue for issue in payload_issues if issue["code"] != "round_count"]
    )


def preflight(collection_root: str) -> dict:
    root, collection_key, games = authoring_batch.scan_source_root(collection_root)
    report_games = []
    invalid = 0
    for game in games:
        entry: dict = {
            "game_key": game.game_key,
            "round_count": game.round_count,
            "path": str(game.path),
            "valid": True,
            "issues": [],
            "rounds": [],
        }
        prompts: list[str] = []
        contexts: list[str] = []
        missing: list[str] = []
        for item in [*game.prompt_files, *game.context_files, *game.payload_files]:
            path = game.path / Path(item.relative)
            if not path.is_file():
                missing.append(item.relative)
                continue
            if item in game.prompt_files:
                prompts.append(path.read_text(encoding="utf-8"))
            elif item in game.context_files:
                contexts.append(path.read_text(encoding="utf-8"))
        if missing:
            entry["valid"] = False
            entry["issues"].append({"code": "recorded_path_missing", "files": missing})
        if not MIN_ROUNDS_PER_GAME <= game.round_count <= MAX_ROUNDS_PER_GAME:
            entry["valid"] = False
            entry["issues"].append({"code": "round_count_out_of_bounds",
                                    "rounds": game.round_count})
        manifest = authoring_batch._source_manifest(game)
        namespace = SimpleNamespace(game_key=game.game_key, manifest_json=manifest)
        rounds_payload = []
        for position, original in enumerate(prompts, start=1):
            effective = authoring_batch._effective_prompt(namespace, position, original, contexts)
            rounds_payload.append({
                "turn_type": "build" if position == 1 else "modify",
                "prompt": effective,
                "scoring_points": [],
            })
            entry["rounds"].append({
                "position": position,
                "turn_type": "build" if position == 1 else "modify",
                "source_file": game.prompt_files[position - 1].relative,
                "prompt_sha256": hashlib.sha256(effective.encode("utf-8")).hexdigest(),
            })
        payload = {"title": game.game_key, "rounds": rounds_payload}
        try:
            issues = task_authoring.validate_draft_snapshot(
                task_authoring.DraftDocumentPayload.model_validate(payload)
            )
        except Exception as error:  # noqa: BLE001 - reported per game below
            entry["valid"] = False
            entry["issues"].append({"code": "payload_invalid", "detail": repr(error)})
            issues = []
        blocking = _blocking(issues)
        if blocking:
            entry["valid"] = False
            entry["issues"].extend(blocking)
        if not entry["valid"]:
            invalid += 1
        report_games.append(entry)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "collection_root": str(root),
        "collection_key": collection_key,
        "game_count": len(games),
        "round_count": sum(game.round_count for game in games),
        "invalid_game_count": invalid,
        "games": report_games,
    }


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    report = preflight(argv[1])
    destination = Path(argv[2])
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        game["game_key"]: game["issues"] for game in report["games"] if not game["valid"]
    }
    print(
        f"题数={report['game_count']} 轮数={report['round_count']} "
        f"失效题数={report['invalid_game_count']} 报告={destination}"
    )
    for key, issues in summary.items():
        print(f"  ✗ {key}: {json.dumps(issues, ensure_ascii=False)[:300]}")
    return 0 if report["invalid_game_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
