"""Run reviewed parent IDs through atomic generation/review and native pilot scoring."""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_decomposition import decompose_rubrics
from app.services.rubric_design.service import calibration_request, score_tracks
from app.services.scene_harness import evaluate_scenes, write_json
from app.services.scoring import score_run


async def calibrate(design_file, checkpoint, ids, source, entry, output, *,
                    harness="codex+gpt-6-astra", timeout=1500, max_attempts=3,
                    decompose=decompose_rubrics, evaluate=evaluate_scenes):
    design_file, source, output = map(lambda p: Path(p).resolve(), [design_file, source, output])
    design = json.loads(design_file.read_text(encoding="utf-8-sig"))
    full = json.loads((design_file.parent / "decomposition-requests" / f"CP{checkpoint:02d}.json").read_text(encoding="utf-8-sig"))
    request, manifest = calibration_request(design, full, ids)
    entry_path = (source / entry).resolve()
    if not entry_path.is_relative_to(source) or not entry_path.is_file():
        raise ValueError("entry must be a file inside the declared original source")
    original_sha = hashlib.sha256(entry_path.read_bytes()).hexdigest()
    repository = Path(__file__).resolve().parents[1]
    code_files = [*sorted((repository / "app/services").rglob("*.py")), Path(__file__).resolve()]
    def code_hashes():
        return {str(f.relative_to(repository)): hashlib.sha256(f.read_bytes()).hexdigest() for f in code_files}
    frozen_code = code_hashes()
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "calibration.json", {**manifest, "request": request,
        "source": str(source), "entry": entry, "entry_sha256": original_sha, "harness": harness,
        "evaluation_code_sha256": frozen_code})

    async def progress(event):
        record = {"at": datetime.now(timezone.utc).isoformat(), **event}
        write_json(output / "status.json", record)
        with (output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    try:
        await progress({"action": "decomposition", "detail": "Generate and independently review selected parents"})
        specification = await decompose(request, output / "atoms", harness_id=harness,
                                        timeout=timeout, max_attempts=max_attempts)
        if specification["publication"] != "full":
            raise ValueError("selected pilot parents were not all published; no native score issued")
        membership = {r["id"]: name for name in ("public", "hidden")
                      for r in design[f"{name}_rubrics"] if r["checkpoint"] == checkpoint}
        specification = {**specification,
            "parent_tracks": {r["id"]: membership[r["id"]] for r in request["rubrics"]},
            "parent_tracks_design_sha256": design["design_sha256"]}
        # Retain the decomposition artifact; this scoring view additionally binds
        # public/hidden membership before any new evidence or judgments are taken.
        write_json(output / "scoring-specification.json", specification)
        criteria = [{"id": r["id"], "description": r["text"], "weight": r["weight"]} for r in request["rubrics"]]
        results, evidence = await evaluate(source=source, entry=entry, criteria=criteria,
            prompt=request["task_prompt"], destination=output / "evidence", harness_id=harness,
            timeout=timeout, max_attempts=max_attempts, record_video=True,
            rubric_specification=specification, on_step=progress)
        if hashlib.sha256(entry_path.read_bytes()).hexdigest() != original_sha:
            raise ValueError("original entry changed during calibration")
        if code_hashes() != frozen_code:
            raise ValueError("evaluation code changed during calibration; evidence retained, no mixed-version score")
        selected_score, _ = score_run(criteria, results, rubric_specification=specification)
        artifact = {"status": "CALIBRATION_RESULT", "formal_ranking_ready": False,
            "design_sha256": design["design_sha256"], "checkpoint": checkpoint,
            "evaluation_code_sha256": frozen_code, "entry_sha256": original_sha,
            "selected_ids": manifest["selected_ids"], "excluded_ids": manifest["excluded_ids"],
            "selected_scoring": selected_score.as_metrics(),
            "full_design_tracks": score_tracks(design, results, checkpoint),
            "results": results, "evidence": evidence,
            "note": "Native pilot only; excluded requirements retain the full design denominator."}
        write_json(output / "result.json", artifact)
        await progress({"action": "completed", "detail": "Pilot result saved with full-design denominator"})
        return artifact
    except Exception as error:
        write_json(output / "failure.json", {"status": "CALIBRATION_NOT_SCORED",
            "error": f"{type(error).__name__}: {error}", "game_failure": False})
        await progress({"action": "evaluation_error", "detail": str(error)})
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--design", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=int)
    parser.add_argument("--ids", required=True, nargs="+")
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--entry", default="index.html")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--harness", default="codex+gpt-6-astra")
    parser.add_argument("--timeout", default=1500, type=int)
    parser.add_argument("--max-attempts", default=3, type=int)
    args = parser.parse_args()
    result = asyncio.run(calibrate(args.design, args.checkpoint, args.ids, args.source, args.entry,
        args.output, harness=args.harness, timeout=args.timeout, max_attempts=args.max_attempts))
    print(json.dumps({"status": result["status"], "file": str(args.output / "result.json")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
