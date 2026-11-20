"""Sequential task batch with per-atom resume and one shared judge concurrency cap.

Batch JSON: {"tasks": [{"id": "T145", "manifest": "T145.json", "output": "runs/T145"}]}.
Paths are relative to the batch JSON. Rerun the same command after interruption;
after the first pass, eligible missing judgments get one automatic extra attempt.
Tasks that need release review are reported without automatic retries.
Use --retry-failed only to explicitly grant a different retry allowance.
"""
import argparse
import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import run_full_task_evaluation as driver
from scripts.inspect_full_task_scope import inspect_scope


async def run_batch(batch_path, output, *, retry_failed=None, extra_attempts=3):
    batch_path, output = Path(batch_path).resolve(), Path(output).resolve()
    tasks = driver.read(batch_path)["tasks"]
    if not tasks or len({task["id"] for task in tasks}) != len(tasks):
        raise ValueError("Batch requires unique nonempty task ids")
    prepared = []
    for task in tasks:
        if not isinstance(task["id"], str) or not task["id"].strip():
            raise ValueError("Task id must be a nonempty string")
        prepared.append({
            **task,
            "manifest": str((batch_path.parent / task["manifest"]).resolve()),
            "output": str((batch_path.parent / task["output"]).resolve()),
        })
    directories = [Path(task["output"]) for task in prepared]
    if any(a == b or a in b.parents or b in a.parents
           for index, a in enumerate(directories) for b in directories[index + 1:]):
        raise ValueError("Batch task output directories must not overlap")
    if output in directories:
        raise ValueError("Batch state directory must differ from task output")
    if len({driver.read(task["manifest"])["policy"].get("base_url") for task in prepared}) > 1:
        # One process holds one JUDGE_API_KEY; never send it to another provider's endpoint.
        raise ValueError("Batch manifests use different judge base_url values; run one batch per endpoint")
    scopes = [inspect_scope(task["manifest"], task.get("checkpoints")) for task in prepared]
    identity = {"batch_sha256": driver.file_sha256(batch_path),
                "manifests": {task["manifest"]: driver.file_sha256(task["manifest"]) for task in prepared},
                "runner_sha256": driver.file_sha256(__file__),
                "driver_sha256": driver.file_sha256(driver.__file__),
                "scope_inventory_sha256": [driver.canonical_hash(scope) for scope in scopes]}
    with driver.output_lock(output):
        identity_path = output / "batch-identity.json"
        if identity_path.exists() and driver.read(identity_path) != identity:
            raise ValueError("Frozen batch changed; use a separate batch state directory")
        if not identity_path.exists():
            driver.write(identity_path, identity)
        for index, scope in enumerate(scopes):
            driver.write(output / "scope-inventories" / f"{index:04d}.json", scope)
        progress = {"status": "RUNNING", "tasks": [
            {"id": task["id"], "status": "QUEUED", "output": task["output"]} for task in prepared]}
        driver.write(output / "progress.json", progress)

        async def run_pass(indices, session, allowance):
            for index in indices:
                task, row = prepared[index], progress["tasks"][index]
                row["status"] = "RUNNING"
                driver.write(output / "progress.json", progress)
                try:
                    if inspect_scope(task["manifest"], task.get("checkpoints")) != scopes[index]:
                        raise ValueError("Scoring scope changed after batch intake")
                    # Reuse frozen capture and completed receipts in either pass.
                    result = await driver.run(
                        Path(task["manifest"]), Path(task["output"]),
                        checkpoints=task.get("checkpoints"), retry_failed=session,
                        extra_attempts=allowance)
                    row.pop("auto_retry_pending", None)
                    elapsed = row.get("wall_seconds", 0) + result["wall_seconds"]
                    row.update(result)
                    row["wall_seconds"] = elapsed
                except driver.EvaluationInterrupted as error:
                    row.update(status="PAUSED", reason=str(error))
                    progress["status"] = "PAUSED"
                    driver.write(output / "progress.json", progress)
                    return False
                except asyncio.CancelledError:
                    row["status"] = progress["status"] = "INTERRUPTED"
                    driver.write(output / "progress.json", progress)
                    raise
                except (ValueError, OSError, driver.InvalidAttempt) as error:
                    # Evidence/identity problems need correction, not a judge retry.
                    row.update(status="ERROR", reason=str(error))
                    progress["status"] = "ERROR"
                    driver.write(output / "progress.json", progress)
                    raise
                driver.write(output / "progress.json", progress)
            return True

        if not await run_pass(range(len(prepared)), retry_failed, extra_attempts):
            return progress
        if retry_failed is None:
            pending = [index for index, row in enumerate(progress["tasks"])
                       if row["status"] == "NEEDS_RETRY" and row.get("auto_retry_pending")]
            if pending:
                progress["phase"] = "AUTO_RETRY"
                if not await run_pass(pending, driver.AUTO_JUDGE_RETRY, 1):
                    return progress
        statuses = {row["status"] for row in progress["tasks"]}
        progress["status"] = next((status for status in ("NEEDS_RETRY", "NEEDS_REVIEW")
                                   if status in statuses), "COMPLETED")
        driver.write(output / "progress.json", progress)
        return progress


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--output", required=True, type=Path, help="Batch state directory")
    parser.add_argument("--resume", action="store_true", help="Explicit alias for the default resume behavior")
    parser.add_argument("--retry-failed", metavar="SESSION")
    parser.add_argument("--extra-attempts", type=int, default=3)
    args = parser.parse_args()
    asyncio.run(run_batch(args.batch, args.output, retry_failed=args.retry_failed,
                          extra_attempts=args.extra_attempts))
