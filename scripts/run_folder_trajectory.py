"""Rejudge frozen checkpoints, two at a time, with immutable rubric provenance.

Preflight: python scripts/run_folder_trajectory.py SPEC --preflight-only
Run:       python scripts/run_folder_trajectory.py SPEC --id REPORT_ID --api URL
Resume the same report with --resume; never automatically re-POST an uncertain request.
"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx

from app.config import settings
from app.routers.folder_eval_router import FolderEvalRequest
from app.services.folder_eval import scan_folder, web_files, folder_root
from app.services.trajectory_eval import compile_rounds


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(spec_path):
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    inputs = {str(spec_path): digest(spec_path)}
    for change in spec["rounds"]:
        if change.get("introduce_file"):
            source = spec_path.parent / change["introduce_file"]
            change["introduce"] += json.loads(source.read_text(encoding="utf-8"))
            inputs[str(source)] = digest(source)
    rounds = compile_rounds(spec)
    scan = scan_folder(spec["root"])
    for item in rounds:
        if item["entry"] not in scan["entries"]:
            raise ValueError(f"Missing entry: {item['entry']}")
        FolderEvalRequest(root=spec["root"], entries=[item["entry"]], criteria=item["criteria"],
                          judge_harness=spec["judge_harness"], judge_timeout=spec["judge_timeout"])
    root = folder_root(spec["root"])
    source_hashes = {p.relative_to(root).as_posix(): digest(p) for p in web_files(root)}
    return {**spec, "rounds": rounds, "input_hashes": inputs, "source_hashes": source_hashes,
            "runner_sha256": digest(Path(__file__)),
            "judge_sha256": digest(Path("app/services/judge.py")),
            "browser_sha256": digest(Path("app/services/browser_tool.py"))}


def save(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


async def execute(args, data, path):
    semaphore = asyncio.Semaphore(2)
    async with httpx.AsyncClient(base_url=args.api, trust_env=False, timeout=120) as client:
        async def run(item):
            async with semaphore:
                if item.get("submitting") and not item.get("task_id"):
                    raise RuntimeError("Uncertain prior POST; inspect Tasks and reconcile task_id before resuming")
                if not item.get("task_id"):
                    item["submitting"] = True
                    save(path, data)
                    response = await client.post("/api/folder-eval", json={
                        "root": data["root"], "entries": [item["entry"]], "criteria": item["criteria"],
                        "display_title": f"{args.id} / cp{item['round']} · 纯评测+录像",
                        "prompt": f"Judge only the supplied active criteria for checkpoint {item['round']} of Neon Outpost. Do not generate or modify game files. Historical scores are not provided. Use runtime evidence; do not fabricate gameplay state. Each criterion needs its own mark and a screenshot sequence. Read-only state inspection is allowed. The video is recorded automatically.",
                        "judge_harness": data["judge_harness"], "judge_timeout": data["judge_timeout"],
                        "record_video": data["record_video"]})
                    response.raise_for_status()
                    task = response.json()
                    item.update(task_id=task["id"], submitting=False)
                    save(path, data)
                    print(f"cp{item['round']} created {task['id']}", flush=True)
                last = None
                while True:
                    response = await client.get(f"/api/eval/{item['task_id']}")
                    response.raise_for_status()
                    task = response.json()
                    if task["status"] != last:
                        last = task["status"]
                        print(f"cp{item['round']} {last}", flush=True)
                    if last in ("completed", "failed", "cancelled", "unmeasurable"):
                        item["task_status"] = last
                        item["run"] = task["runs"][0] if task["runs"] else None
                        save(path, data)
                        break
                    await asyncio.sleep(15)
        await asyncio.gather(*(run(item) for item in data["rounds"]))
        report = await client.get(f"/api/trajectories/{args.id}")
        report.raise_for_status()
        data["summary"] = report.json()
        root = Path(data["root"])
        data["source_unchanged"] = all((root / name).is_file() and digest(root / name) == sha for name, sha in data["source_hashes"].items())
        save(path, data)
        print(json.dumps({"complete": data["summary"]["complete"], "source_unchanged": data["source_unchanged"]}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--id")
    parser.add_argument("--api", default="http://127.0.0.1:8404")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    data = prepare(args.spec.resolve())
    print(json.dumps({"rounds": [{"round": r["round"], "new": len(r["new_ids"]), "reg": len(r["regression_ids"]),
                                 "rem": len(r["absence_ids"])} for r in data["rounds"]],
                      "source_files": len(data["source_hashes"]), "record_video": data["record_video"]}), flush=True)
    if args.preflight_only:
        return
    if not args.id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in args.id):
        parser.error("--id must be a nonempty alphanumeric report ID (hyphens/underscores allowed)")
    path = settings.data_dir / "trajectories" / f"{args.id}.json"
    if args.resume:
        old = json.loads(path.read_text(encoding="utf-8"))
        for key in ("input_hashes", "source_hashes", "judge_harness", "judge_timeout", "record_video", "runner_sha256", "judge_sha256", "browser_sha256"):
            if old[key] != data[key]:
                parser.error(f"Resume fingerprint mismatch: {key}")
        data = old
    elif path.exists():
        parser.error("Report exists; use --resume or a new ID")
    path.parent.mkdir(parents=True, exist_ok=True)
    save(path, data)
    asyncio.run(execute(args, data, path))


if __name__ == "__main__":
    main()
