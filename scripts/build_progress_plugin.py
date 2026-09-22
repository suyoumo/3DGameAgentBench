"""Generate/validate a plugin without starting an evaluation or creating score records."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.progress_build import BuildRequest, create_job, job_path, read, run_job


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--entry", default="index.html")
    parser.add_argument("--target", action="append", default=[], help="Optional manual ID=description; omit to discover ALL native checkpoints")
    parser.add_argument("--progress-harness", default="codex+gpt-5.6-sol")
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    targets = []
    for value in args.target:
        key, sep, description = value.partition("=")
        if not sep:
            parser.error("--target requires ID=description")
        targets.append({"id": key, "description": description})
    job = create_job(BuildRequest(root=args.root, entry=args.entry, targets=targets,
        progress_harness=args.progress_harness, attempts=args.attempts, timeout=args.timeout))
    print(f"Progress plugin job: {job}", flush=True)
    print(f"Artifacts: {job_path(job).resolve()}", flush=True)
    await run_job(job)
    result = read(job_path(job) / "status.json")
    print(json.dumps({"id": job, "state": result["state"], "attempts": result["attempts"]}, ensure_ascii=False), flush=True)
    return 0 if result["state"] == "validated" else 1


if __name__ == "__main__":
    # Windows pipe encodings can otherwise turn a completed build into a CLI error
    # merely because its JSON contains Chinese descriptions or review feedback.
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(asyncio.run(main()))
