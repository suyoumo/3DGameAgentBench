"""Explicit valid observation fixtures; these do not simulate provider provenance."""


def observation(verdict="PASS", label="file-title", reasoning="visible"):
    return {"verdict": verdict, "evidence_snapshots": [label], "reasoning": reasoning,
            "coverage": {"trigger": "not_required", "branch": "observed", "window": "not_required",
                         "witness": "observed_fact" if verdict == "PASS" else "observed_counterexample",
                         "input_indices": [], "snapshot_labels": [label], "missing": []}}
