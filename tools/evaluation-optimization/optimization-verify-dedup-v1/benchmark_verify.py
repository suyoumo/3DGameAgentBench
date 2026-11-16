"""Aggregate the before/after benchmark over a real historical work directory.

Runs benchmark_probe.py once per actor (frozen v61 base, derived vd-v1) in a
separate process each -- the two actors share package names -- with the frozen
base actor's own virtualenv python. Read-only, zero API, zero credentials.
"""
import json
from pathlib import Path
import subprocess
import sys

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-vd-v1"
PYTHON = BASE / ".venv" / "bin" / "python"
HISTORICAL = (ROOT / "output-minimax-t009-h03-retry-v33" / "T009" / "H03"
              / "acquisition-attempts" / "002")


def probe(actor, mode):
    result = subprocess.run(
        [str(PYTHON), "-B", str(WORK / "benchmark_probe.py"), str(actor), str(HISTORICAL), mode],
        capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": "/tmp", "PYTHONPATH": ""},
    )
    if result.returncode != 0:
        raise SystemExit(f"probe failed for {actor} {mode}:\n{result.stdout}\n{result.stderr}")
    return json.loads(result.stdout)


def main():
    report = {"historical_work": str(HISTORICAL),
              "verify": {"base": probe(BASE, "verify"), "dedup": probe(ACTOR, "verify")},
              "material": {"base": probe(BASE, "material"), "dedup": probe(ACTOR, "material")}}
    verify, material = report["verify"], report["material"]
    base_total = verify["base"]["baseline_total_ms"]
    dedup_total = verify["dedup"]["dedup_total_ms"]
    material_base = material["base"]["total_ms"]
    material_dedup = material["dedup"]["total_ms"]
    report["summary"] = {
        "verify_calls_replayed": verify["base"]["verify_calls_v61_cadence"],
        "verify_baseline_ms": base_total,
        "verify_dedup_ms": dedup_total,
        "verify_speedup": round(base_total / dedup_total, 2) if dedup_total else None,
        "verify_cpu_reduction_pct": round(100 * (1 - dedup_total / base_total), 1) if base_total else None,
        "material_baseline_ms": material_base,
        "material_dedup_ms": material_dedup,
        "material_speedup": round(material_base / material_dedup, 2) if material_dedup else None,
        "material_cpu_reduction_pct": round(100 * (1 - material_dedup / material_base), 1)
        if material_base else None,
        "combined_baseline_ms": round(base_total + material_base, 1),
        "combined_dedup_ms": round(dedup_total + material_dedup, 1),
        "combined_speedup": round((base_total + material_base) / (dedup_total + material_dedup), 2),
        "combined_cpu_reduction_pct": round(
            100 * (1 - (dedup_total + material_dedup) / (base_total + material_base)), 1),
    }
    path = WORK / "benchmark-report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print("full verify ms (base/dedup):",
          verify["base"]["full_verify_ms_best_of_5"], "/",
          verify["dedup"]["full_verify_ms_best_of_5"])
    print("incremental verify ms:", verify["dedup"]["incremental_verify_ms_best_of_5"])
    print("material per-call ms (dedup):", material["dedup"]["per_call_ms"])


if __name__ == "__main__":
    main()
