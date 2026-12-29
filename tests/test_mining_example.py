"""Exercise the miner on the same task as the runner and evaluator."""
import json
from pathlib import Path
import subprocess
import sys

from mining_module.cli import main


ROOT = Path(__file__).resolve().parents[1]


def test_cube_proposal_requires_a_real_counterexample(tmp_path, capsys):
    out = tmp_path / "demo"
    subprocess.run(
        [sys.executable, "examples/mining/prepare.py", "--output", str(out)],
        cwd=ROOT,
        check=True,
    )
    request = json.loads((out / "requests/CP02.json").read_text(encoding="utf-8"))
    assert [old["checkpoint"] for old in request["history"]] == [1]
    assert request["task_prompt"] == (ROOT / "examples/tasks/T001/round2_prompt.md").read_text().strip()
    assert [row["checkpoint"] for row in json.loads(
        (out / "design/request.json").read_text(encoding="utf-8")
    )["rounds"]] == [1, 2]

    proposal = out / "T001.mined.json"
    args = ["stage1", "--task", "T001", "--group", "1组", "--dataset-root", str(out),
            "--mined", str(proposal)]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    evidence = next(c for c in report["checks"] if c["id"] == "S1-3")
    assert evidence["metrics"]["verified_refs"] == 1

    doc = json.loads(proposal.read_text(encoding="utf-8"))
    parent = doc["rounds"][0]["hidden_parents"][0]
    parent["would_fail"]["evidence_refs"][0]["quote"] = "This statement is absent."
    proposal.write_text(json.dumps(doc), encoding="utf-8")
    assert main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert any(c["id"] == "S1-3" and c["status"] == "FAIL" for c in report["checks"])
