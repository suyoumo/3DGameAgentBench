"""Verify stored source/snapshot hashes and HTTP accessibility of original evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from app.config import settings


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def audit(report_path, api):
    data = json.loads(report_path.read_text(encoding="utf-8"))
    output = {"source_unchanged": True, "rounds": []}
    root = Path(data["root"])
    output["source_unchanged"] = all((root / name).is_file() and sha(root / name) == expected
                                     for name, expected in data["source_hashes"].items())
    with httpx.Client(base_url=api, trust_env=False, timeout=60) as client:
        response = client.get(f"/api/trajectories/{report_path.stem}")
        response.raise_for_status()
        output["metrics"] = response.json()
        for item in output["metrics"]["rounds"]:
            if not item.get("run_id"):
                output["rounds"].append({"round": item["round"], "complete": False})
                continue
            task_id, run_id = item["task_id"], item["run_id"]
            snapshot = settings.sandbox_dir / task_id / run_id
            snapshot_ok = all((snapshot / name).is_file() and sha(snapshot / name) == expected
                              for name, expected in data["source_hashes"].items())
            response = client.get(f"/api/eval/{task_id}/runs/{run_id}/replay-evidence")
            response.raise_for_status()
            evidence = response.json()
            suffix = "_retry" if evidence.get("attempt", 1) > 1 else ""
            verdict_path = settings.sandbox_dir / task_id / f"judge_{run_id}{suffix}" / "verdict.json"
            verdict_errors = None
            if verdict_path.is_file():
                raw = json.loads(verdict_path.read_text(encoding="utf-8-sig"))
                stored = {row["criterion_id"]: row for row in evidence["verdicts"]}
                verdict_errors = [row["criterion_id"] for row in raw
                                  if row["criterion_id"] not in stored or
                                  stored[row["criterion_id"]]["judge_reasoning"] != row.get("reasoning", row.get("judge_reasoning", "")) or
                                  stored[row["criterion_id"]]["passed"] != row["passed"]]
            images = evidence["screenshots"]
            errors = []
            for image in images:
                chunk = client.get(image["url"])
                if chunk.status_code != 200 or not chunk.content.startswith(b"\x89PNG\r\n\x1a\n"):
                    errors.append(image["name"])
            video = evidence["video"]
            available = video.get("status") == "available"
            video_check = {"status": video.get("status")}
            if available:
                chunk = client.get(video["url"], headers={"Range": "bytes=0-127"})
                video_check.update(url=video["url"], range_status=chunk.status_code,
                                   content_type=chunk.headers.get("content-type"),
                                   webm_header=chunk.content.startswith(bytes.fromhex("1a45dfa3")),
                                   content_range=chunk.headers.get("content-range"))
                available = chunk.status_code == 206 and video_check["webm_header"]
            result = {"round": item["round"], "snapshot_unchanged": snapshot_ok,
                      "screenshots": len(images), "screenshot_errors": errors, "video": video_check,
                      "verdict_errors": verdict_errors,
                      "rubric_images": {c["id"]: sum(c["id"] in image.get("criterion_ids", []) for image in images)
                                        for c in evidence["criteria"]},
                      "complete": item["status"] == "completed" and item["run_status"] == "completed"
                                  and snapshot_ok and available and bool(images) and not errors and verdict_errors == []}
            output["rounds"].append(result)
    output["verified"] = output["source_unchanged"] and all(r["complete"] for r in output["rounds"])
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--api", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = audit(args.report, args.api)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"verified": result["verified"], "rounds": [
        {k: r.get(k) for k in ("round", "complete", "screenshots", "video")} for r in result["rounds"]]}, ensure_ascii=False))
    sys.exit(0 if result["verified"] else 1)
