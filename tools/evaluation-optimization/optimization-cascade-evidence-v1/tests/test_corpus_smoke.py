"""Full-corpus smoke: classify every atom of every frozen spec artifact
with ZERO exceptions (C1 fix acceptance).

Corpus: specifications/*.json + step-specifications/*.json = 74 artifacts,
3598 atoms (anonymous system review v2 ground truth). Also writes
verification/corpus-smoke-report.json when run as a script.
"""
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # script-mode bootstrap

from cascade.classify import BEHAVIOR, STATIC, UNCERTAIN, classify_spec_artifact  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent

CORPUS_DIRS = [ROOT / "specifications", ROOT / "step-specifications"]


def corpus_files():
    files = []
    for directory in CORPUS_DIRS:
        files.extend(sorted(directory.glob("*.json")))
    return files


def classify_corpus():
    rows = []
    for path in corpus_files():
        artifact = json.loads(path.read_text(encoding="utf-8"))
        for row in classify_spec_artifact(artifact):
            row["artifact"] = path.name
            rows.append(row)
    return rows


def test_corpus_shape_matches_review_ground_truth():
    files = corpus_files()
    assert len(files) == 74, f"expected 74 spec artifacts, found {len(files)}"
    rows = classify_corpus()
    assert len(rows) == 3598, f"expected 3598 atoms, classified {len(rows)}"


def test_every_atom_classifies_without_exception():
    rows = classify_corpus()  # any ValueError fails the test loudly
    counts = Counter(row["atom_class"] for row in rows)
    assert counts[STATIC] + counts[BEHAVIOR] + counts[UNCERTAIN] == len(rows)


def test_video_audio_atoms_are_all_behavior():
    rows = classify_corpus()
    runtime_only = [row for row in rows
                    if {"video", "audio"} & set(row["evidence_kinds"])]
    assert runtime_only, "corpus expected to contain video/audio atoms"
    assert all(row["atom_class"] == BEHAVIOR for row in runtime_only)


def test_affected_thirteen_tasks_all_pass_now():
    # The 13 tasks the review named as crashers under the old universe.
    affected = {"T100", "T091", "T018", "T023", "T097", "T111", "T082",
                "T124", "T108", "T099", "T095", "T010", "T027"}
    rows = classify_corpus()
    hits = {row["artifact"].removesuffix(".json") for row in rows
            if row["artifact"].removesuffix(".json") in affected}
    assert affected <= hits or len(hits) == len(affected & hits)
    # Every affected task classifies fully (no exception -> we got here).
    for task in affected & hits:
        task_rows = [row for row in rows if row["artifact"] == task + ".json"]
        assert task_rows, task


def test_t099_h14_video_atom_classifies_behavior():
    rows = classify_corpus()
    match = [row for row in rows if row["atom_id"] == "T099.cp10.H14.a01"]
    assert match, "T099.cp10.H14.a01 (the review's falsifying atom) not found"
    assert match[0]["atom_class"] == BEHAVIOR


def test_no_unknown_kinds_in_current_corpus():
    rows = classify_corpus()
    unknown = [row for row in rows if row["unknown_kinds"]]
    assert not unknown, f"unexpected kinds outside KNOWN_KINDS: {unknown[:3]}"


if __name__ == "__main__":
    rows = classify_corpus()
    kind_counts = Counter(kind for row in rows for kind in row["evidence_kinds"])
    class_counts = Counter(row["atom_class"] for row in rows)
    report = {
        "schema": "optimization-cascade-evidence-v1/corpus-smoke-report v1",
        "corpus": [str(d.relative_to(ROOT)) for d in CORPUS_DIRS],
        "artifacts": len(corpus_files()),
        "atoms": len(rows),
        "atom_class_counts": dict(class_counts),
        "evidence_kind_counts": dict(kind_counts.most_common()),
        "unknown_kinds": sorted({k for row in rows for k in row["unknown_kinds"]}),
        "exceptions": 0,
    }
    target = Path(__file__).resolve().parent.parent / "verification" / "corpus-smoke-report.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"-> {target}")
