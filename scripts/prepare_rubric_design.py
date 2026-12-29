"""Pack existing CP requests and explicitly selected, anonymized discovery files."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design.schema import DesignRequest, validate_candidate_pool
from app.services.rubric_design.service import discovery_scope


def prepare(requests, candidates, output, task_id, *, discovery_mode="five_candidate"):
    candidates = candidates or []
    validate_candidate_pool([candidate["label"] for candidate in candidates], discovery_mode,
                            allow_empty=True)
    rounds = []
    provenance = {"requests": [], "candidates": {}}
    for path in sorted(Path(requests).glob("CP[0-9][0-9].json")):
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        rounds.append({"checkpoint": raw["checkpoint"], "task_prompt": raw["task_prompt"],
                       "original_rubrics": raw["rubrics"]})
        provenance["requests"].append({"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    evidence, pool = [], []
    for index, candidate in enumerate(candidates, 1):
        label = f"A{index:02d}"
        pool.append(label)
        provenance["candidates"][label] = candidate
        for item in candidate["files"]:
            path = Path(item["path"]).resolve()
            content = path.read_bytes()
            sample = {"id": f"E{len(evidence) + 1:03d}", "candidate": label,
                      "checkpoint": item["checkpoint"], "kind": item["kind"],
                      "sha256": hashlib.sha256(content).hexdigest(), "scope": item["scope"]}
            if item["kind"] == "image":
                if path.suffix.lower() != ".png":
                    raise ValueError("discovery images must be PNG")
                sample["image_file"] = str(path)
            else:
                text = content.decode("utf-8-sig")
                lines = text.splitlines(keepends=True)
                start, end = item.get("start_line", 1), item.get("end_line", len(lines))
                if not 1 <= start <= end <= len(lines):
                    raise ValueError("invalid explicitly selected source line range")
                sample["content"] = "".join(lines[start - 1:end])
                full_sha = sample['sha256']
                sample['sha256'] = hashlib.sha256(sample['content'].encode()).hexdigest()
                sample["scope"] += f"; supplied lines {start}-{end} of {len(lines)}; full-file SHA256 {full_sha}"
            evidence.append(sample)
    request = DesignRequest(task_id=task_id, rounds=rounds, evidence=evidence,
                            expected_candidates=pool, discovery_mode=discovery_mode)
    provenance["discovery_scope"] = discovery_scope(request)
    # Do not start remote calls with input already known to exceed the transport budget.
    if len(json.dumps(request.model_dump(mode="json"), ensure_ascii=False)) > 800_000:
        raise ValueError("authoring input exceeds 800k characters; explicitly select narrower discovery ranges")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    (output / "request.json").write_text(json.dumps(request.model_dump(mode="json"), ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    (output / "private-provenance.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2),
                                                    encoding="utf-8")
    return request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", required=True, type=Path)
    parser.add_argument("--candidates", type=Path, help="Private candidate labels and selected files; default requires five")
    parser.add_argument("--discovery-mode", choices=["five_candidate", "three_candidate_exploratory"],
                        default="five_candidate", help="Three candidates require explicit exploratory mode")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    candidates = json.loads(args.candidates.read_text(encoding="utf-8-sig")) if args.candidates else []
    request = prepare(args.requests, candidates, args.output, args.task_id,
                      discovery_mode=args.discovery_mode)
    print(json.dumps({"rounds": len(request.rounds), "evidence": len(request.evidence),
                      "candidates": len(request.expected_candidates),
                      "discovery_scope": discovery_scope(request)}))


if __name__ == "__main__":
    main()
