import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "scripts" / "sota_eval"


class SotaEvalHarnessTests(unittest.TestCase):
    def run_script(self, name: str, env: dict[str, str], *args: str) -> None:
        subprocess.run(
            [sys.executable, str(HARNESS / name), *args],
            cwd=ROOT,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

    def test_executable_harness_has_one_canonical_location(self):
        documentation_files = {
            path.name
            for path in (ROOT / "docs" / "eval-methodology" / "harness").iterdir()
            if path.is_file()
        }
        self.assertEqual(documentation_files, {"README.md"})
        self.assertTrue((HARNESS / "build_index.py").is_file())

        for path in HARNESS.iterdir():
            if path.suffix in {".py", ".js", ".md"}:
                self.assertNotIn("/Users/yuanhang.xiao", path.read_text(encoding="utf-8"))

    def test_empty_dataset_pipeline_uses_configured_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = {
                name: root / name
                for name in ("results", "spec-187", "user-a", "user-b")
            }
            for path in inputs.values():
                path.mkdir()
            output = root / "output"
            reports = root / "reports"
            backup = root / "backup"
            env = os.environ.copy()
            env.update(
                {
                    "SOTA_EVAL_REPO_ROOT": str(ROOT),
                    "SOTA_EVAL_RESULTS_ROOT": str(inputs["results"]),
                    "SOTA_EVAL_SPEC_187_ROOT": str(inputs["spec-187"]),
                    "SOTA_EVAL_USER_A_ROOT": str(inputs["user-a"]),
                    "SOTA_EVAL_USER_B_ROOT": str(inputs["user-b"]),
                    "SOTA_EVAL_OUTPUT_ROOT": str(output),
                    "SOTA_EVAL_REPORT_DIR": str(reports),
                    "SOTA_EVAL_BACKUP_DIR": str(backup),
                }
            )

            self.run_script("build_index.py", env)
            self.run_script("extract_rubrics.py", env, "--set", "T")
            self.run_script("stage_blind.py", env)
            self.assertFalse((output / "smoke.jsonl").exists())
            self.run_script("audit_runs.py", env)
            self.run_script("aggregate.py", env)

            index = json.loads((output / "artifact_index.json").read_text())
            self.assertEqual(index["results_root"], str(inputs["results"].resolve()))
            self.assertTrue((output / "rubrics" / "_summary.json").is_file())
            self.assertTrue((output / "run_audit.json").is_file())
            self.assertEqual(json.loads((output / "summary.json").read_text()), {})
            self.assertTrue((reports / "review-progress.md").is_file())
            self.assertTrue((backup / "summary.json").is_file())
            self.assertTrue((output / "remaining_keys.json").is_file())


if __name__ == "__main__":
    unittest.main()
