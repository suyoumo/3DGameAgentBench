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
        for name in ("build_index.py", "review_workflow.js", "weakness_workflow.js",
                     "judge_prompt.md", "verify_prompt.md", "weakness_prompt.md"):
            self.assertTrue((HARNESS / name).is_file())
            self.assertFalse(list((ROOT / "docs").rglob(name)))
        for path in HARNESS.iterdir():
            if path.suffix in {".py", ".js", ".md"}:
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"/(?:Users|Volumes|home)/[^/]+/")

    def test_blind_stage_reuses_only_the_same_round_and_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "out"
            output.mkdir()
            env = dict(os.environ, SOTA_EVAL_OUTPUT_ROOT=str(output))
            rounds = {}
            for cp in (1, 2):
                game = root / f"cp{cp}"
                game.mkdir()
                entry = game / "index.html"
                entry.write_text(f"Round {cp}", encoding="utf-8")
                (game / "README.md").write_text("Excluded", encoding="utf-8")
                rounds[str(cp)] = {"serve_root": str(game), "entry": str(entry)}
            assets = root / "shared"
            assets.mkdir()
            (assets / "sprite.png").write_bytes(b"original")
            rounds["1"]["asset_overlay"] = {"assets": str(assets)}
            index = {"tasks": {"T001": {"rounds_expected": 2, "models": {"gpt6": {"rounds": rounds}}}}}
            (output / "artifact_index.json").write_text(json.dumps(index), encoding="utf-8")
            self.run_script("stage_blind.py", env, "--round", "1")
            stage = output / "stage" / "T001"
            entry = stage / "A" / "index.html"
            manifest = stage / "candidates.json"
            private = output / "_private" / "blind_map.json"
            self.assertEqual(entry.read_text(), "Round 1")
            self.assertFalse((stage / "A" / "README.md").exists())
            self.assertEqual(json.loads(manifest.read_text())["candidates"][0]["round"], 1)
            before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (manifest, private, entry)}
            self.run_script("stage_blind.py", env, "--tasks", "T001", "--round", "1")

            def must_refuse(round_number):
                with self.assertRaises(subprocess.CalledProcessError) as failure:
                    self.run_script("stage_blind.py", env, "--round", round_number)
                self.assertIn("fresh SOTA_EVAL_OUTPUT_ROOT", failure.exception.stderr)
                for path, original in before.items():
                    self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), original)

            must_refuse("final")
            models = index["tasks"]["T001"]["models"]
            models["opus5"] = models.pop("gpt6")
            (output / "artifact_index.json").write_text(json.dumps(index), encoding="utf-8")
            must_refuse("1")
            models["gpt6"] = models.pop("opus5")
            (output / "artifact_index.json").write_text(json.dumps(index), encoding="utf-8")
            (assets / "sprite.png").write_bytes(b"modified")
            must_refuse("1")
            self.assertEqual((stage / "A" / "assets" / "sprite.png").read_bytes(), b"original")
            (assets / "sprite.png").write_bytes(b"original")
            sprite = stage / "A" / "assets" / "sprite.png"
            sprite.rename(root / "saved-sprite.png")
            must_refuse("1")
            (root / "saved-sprite.png").rename(sprite)
            (stage / "A" / "obsolete.js").write_text("stale")
            must_refuse("1")
            self.assertFalse((root / "cp1" / "obsolete.js").exists())
            self.assertEqual((root / "cp1" / "index.html").read_text(), "Round 1")
            self.assertEqual((root / "cp2" / "index.html").read_text(), "Round 2")

            fresh = root / "fresh"
            fresh.mkdir()
            (fresh / "artifact_index.json").write_text(json.dumps(index), encoding="utf-8")
            self.run_script("stage_blind.py", dict(env, SOTA_EVAL_OUTPUT_ROOT=str(fresh)))
            self.assertEqual((fresh / "stage" / "T001" / "A" / "index.html").read_text(), "Round 2")

    def test_blind_stage_rejects_missing_or_symlinked_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game = root / "game"
            game.mkdir()
            entry = game / "index.html"
            model = {"rounds": {"1": {"serve_root": str(game), "entry": str(entry)}}}
            index = {"tasks": {"T001": {"models": {"gpt6": model}}}}
            (root / "artifact_index.json").write_text(json.dumps(index), encoding="utf-8")
            env = dict(os.environ, SOTA_EVAL_OUTPUT_ROOT=str(root))
            with self.assertRaises(subprocess.CalledProcessError):
                self.run_script("stage_blind.py", env)
            outside = root / "source.html"
            outside.write_text("private")
            entry.symlink_to(outside)
            with self.assertRaises(subprocess.CalledProcessError):
                self.run_script("stage_blind.py", env)
            self.assertFalse((root / "stage" / "T001").exists())
            self.assertEqual(outside.read_text(), "private")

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
