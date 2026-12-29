"""Rebase an exported owner-check package onto this machine without changing specs.

The original manifests remain historical records. New manifests use the package's
latest complete, shared specifications and pass the normal trajectory preflight.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.rubric_specification import specification_hash, validate_rubric_specification
from scripts.run_folder_trajectory import prepare as preflight


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def prepare(package_root: Path, output: Path):
    package_root, output = package_root.resolve(), output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    sources = sorted((package_root / "scoring-manifests-original").glob("*/*.json"))
    if not sources:
        raise ValueError("No original scoring manifests found")
    manifests, fingerprints, requests = {}, {}, {}
    # Exported CP-specific manifests can differ in which frozen spec they attach.
    # Entries and original parent tables must agree before selecting one trajectory.
    for source in sources:
        model = source.parent.name
        original = read_json(source)
        signature = [(r["checkpoint"], r["entry"], r["criteria"]) for r in original["rounds"]]
        if model in manifests:
            if signature != manifests[model]["signature"]:
                raise ValueError(f"Conflicting original manifests for {model}: {source}")
            continue
        manifest = {k: v for k, v in original.items() if k != "rounds"}
        manifest["root"] = str(package_root / "game-source" / model)
        manifest["rounds"] = []
        manifest["source_provenance"] = {
            "original_manifest": str(source),
            "original_manifest_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "specification_selection": "latest complete; new evaluation, not historical replay",
        }
        for row in original["rounds"]:
            cp = row["checkpoint"]
            spec_path = package_root / "rubrics-latest-complete" / f"CP{cp:02d}.json"
            artifact = validate_rubric_specification(read_json(spec_path), row["criteria"])
            request = artifact["input"]
            if request["checkpoint"] != cp:
                raise ValueError(f"Specification checkpoint mismatch: {spec_path}")
            prompt_path = package_root / "game-source" / model / "prompts" / f"round-{cp:02d}.md"
            if prompt_path.exists():
                bundled = prompt_path.read_text(encoding="utf-8-sig")
                # Authoring packages prepend transport instructions; the frozen
                # input records the original round request, not that wrapper.
                marker = "# Original round request\n"
                original_prompt = bundled.split(marker, 1)[1] if marker in bundled else bundled
                if original_prompt.strip() != request["task_prompt"].strip():
                    raise ValueError(f"Bundled prompt differs from frozen input: {prompt_path}")
            fingerprint = specification_hash(artifact)
            if cp in fingerprints and fingerprints[cp] != fingerprint:
                raise ValueError(f"Models use different specifications at CP{cp}")
            fingerprints[cp], requests[cp] = fingerprint, request
            manifest["rounds"].append({
                "checkpoint": cp, "entry": row["entry"], "criteria": row["criteria"],
                "prompt": request["task_prompt"], "history": request["history"],
                "rubric_specification_file": str(spec_path),
            })
        manifests[model] = {"signature": signature, "manifest": manifest}
    summary = {"package_root": str(package_root), "models": sorted(manifests),
               "checkpoints_per_model": len(requests),
               "specification_sha256": fingerprints, "preflight": {}}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary) / "inputs"
        staging.mkdir()
        for model, data in manifests.items():
            path = staging / f"{model}.json"
            path.write_text(json.dumps(data["manifest"], ensure_ascii=False, indent=2), encoding="utf-8")
            result = preflight(path)
            summary["preflight"][model] = {"checkpoints": len(result["rounds"]),
                                           "source_files": len(result["source_hashes"])}
        (staging / "requests").mkdir()
        for cp, request in requests.items():
            (staging / "requests" / f"CP{cp:02d}.json").write_text(
                json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
        (staging / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        staging.rename(output)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.package_root, args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
