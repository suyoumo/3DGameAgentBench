"""Black-box tests using only temporary, synthetic runner output."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parent
STANDARD = {"input": 2, "cached": 0.5, "write": 3, "output": 4}
RATES = {"model": "example-judge", "standard": STANDARD, "long_above_prompt_tokens": 100,
         "long": {key: value * 2 for key, value in STANDARD.items()}}


class ObserverTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.rates = self.root / "rates.json"
        self.rates.write_text(json.dumps(RATES), encoding="utf-8")

    def cli(self, script, *args, error=None):
        proc = subprocess.run([sys.executable, "-IB", str(TOOLS / script), *map(str, args)],
                              cwd=self.root, env={}, capture_output=True, text=True, timeout=10)
        if error:
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(error, proc.stderr)
            self.assertEqual(proc.stdout, "")
        else:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

    def receipt(self, location, identity, usage, **kwargs):
        file = self.run_dir / location / "invocations" / identity / "process.json"
        file.parent.mkdir(parents=True)
        record = {"schema": "judge-invocation/v1", "invocation_id": identity,
                  "model": "example-judge", "usage": usage, **kwargs}
        file.write_text(json.dumps(record), encoding="utf-8")
        return file

    def scan(self, *args, **kwargs):
        return self.cli("spend_monitor.py", "receipts", self.run_dir, *args, **kwargs)

    def file_state(self):
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) if p.is_file() else None
                for p in self.root.rglob("*")}

    def test_receipt_copies_tiers_and_read_only(self):
        usage = {"prompt_tokens": 100, "completion_tokens": 5,
                 "prompt_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 30},
                 "completion_tokens_details": {"reasoning_tokens": 3}}
        file = self.receipt("task/A", "one", usage)
        self.receipt("task/A/capture-runs/old", "one", usage)
        self.receipt("task/B", "two", {**usage, "prompt_tokens": 101}, status="failed")
        self.receipt("task/B/source", "source-copy", usage)
        self.receipt("task/B/game", "game-copy", usage)
        self.receipt("task/B", "cli", usage, schema="local-judge-invocation/v1")
        (self.run_dir / "task/A/build-process.json").write_bytes(file.read_bytes())
        before = self.file_state()
        sample = self.scan("--rates", self.rates)
        self.assertEqual(sample["total"], {
            "calls": 2, "calls_without_supported_usage": 0, "prompt_tokens": 201, "completion_tokens": 10,
            "cached_tokens": 40, "write_tokens": 60, "priced_calls": 2, "estimated_usd_known": "0.000664"})
        self.assertEqual([(r["parent"], r["estimated_usd_known"]) for r in sample["parents"]],
                         [("A", "0.00022"), ("B", "0.000444")])
        self.assertIsNone(self.scan()["total"]["estimated_usd_known"])
        self.assertEqual(before, self.file_state())

    def test_unknown_is_not_zero_and_model_must_match(self):
        for i, usage in enumerate((None, {}, {"input_tokens": 6, "output_tokens": 2},
                                   {"prompt_tokens": True, "completion_tokens": 1},
                                   {"prompt_tokens": 5, "completion_tokens": 0,
                                    "prompt_tokens_details": {"cached_tokens": 6}})):
            self.receipt("task/A", str(i), usage)
        self.receipt("task/A", "other", {"prompt_tokens": 4, "completion_tokens": 2},
                     actual_model="different-judge")
        summary = self.scan("--rates", self.rates)["total"]
        self.assertEqual(summary["calls"], 6)
        self.assertEqual(summary["calls_without_supported_usage"], 5)
        self.assertEqual(summary["prompt_tokens"], 4)
        self.assertEqual(summary["priced_calls"], 0)
        self.assertIsNone(summary["estimated_usd_known"])

    def test_zero_usage_is_distinct_from_no_receipts(self):
        self.assertIsNone(self.scan("--rates", self.rates)["total"]["estimated_usd_known"])
        self.rates.write_text(json.dumps({"model": "example-judge", "standard": STANDARD}))
        self.receipt("task/A", "zero", {"prompt_tokens": 0, "completion_tokens": 0})
        self.assertEqual(self.scan("--rates", self.rates)["total"]["estimated_usd_known"], "0.0")

    def test_conflicting_copies_or_parents_are_not_silently_counted(self):
        usage = {"prompt_tokens": 1, "completion_tokens": 2}
        self.receipt("task/A", "one", usage)
        copy = self.receipt("task/A/backup", "one", None)
        self.scan(error="conflicting copies")
        copy.unlink()
        self.receipt("task/B", "one", usage)
        self.scan(error="owners")

    def test_bad_rates_are_rejected(self):
        for bad in (-1, True, "1", float("nan"), float("inf")):
            with self.subTest(rate=bad):
                self.rates.write_text(json.dumps({**RATES, "standard": {**STANDARD, "input": bad}}))
                self.scan("--rates", self.rates, error="finite nonnegative")

    def test_ledger_does_not_treat_unknown_as_free_or_accumulate_running_total(self):
        file = self.root / "ledger.jsonl"
        rows = [
            {"usage": {"prompt_tokens": 3, "completion_tokens": 1}, "cost_usd": 0.0025, "cumulative_usd": 10},
            {"usage": None, "cost_basis": "reserve_usage_missing", "cost_usd": 4},
            {"status": "refused_hard_cap", "cost_usd": 0},
            {"status": "upstream_unreachable", "cost_usd": 0},
        ]
        file.write_text("\n\n".join(map(json.dumps, rows)))
        before = self.file_state()
        report = self.cli("spend_monitor.py", "ledger", file)
        self.assertEqual([report[k] for k in ("rows", "refused_before_send", "cost_rows_with_usage",
                                              "reserve_rows", "unknown_cost_rows", "recorded_estimate_usd")],
                         [4, 1, 1, 1, 1, "4.0025"])
        self.assertEqual(before, self.file_state())
        file.write_text(json.dumps(rows[-1]))
        self.assertIsNone(self.cli("spend_monitor.py", "ledger", file)["recorded_estimate_usd"])
        file.write_text(json.dumps(rows[0]) + "\n{")
        self.cli("spend_monitor.py", "ledger", file, error="row 2")

    def test_progress_separates_parallel_paused_and_skipped(self):
        file = self.run_dir / "progress.json"
        data = {"status": "RUNNING", "total_parents": 7, "wall_seconds_this_run": None, "tasks": {
            "a": {"status": "RUNNING", "parents": [{"parent_id": "1", "status": "COMPLETED"}],
                  "current_parents": ["2", "3"]},
            "b": {"status": "PAUSED", "parents": [{"parent_id": "4", "status": "PAUSED"},
                                                   {"parent_id": "5", "status": "SKIPPED_SATURATED"}]},
            "c": {"status": "RUNNING", "parents": [], "current_parent": "6"},
        }}
        file.write_text(json.dumps(data))
        before = self.file_state()
        report = self.cli("progress_dashboard.py", file)
        self.assertEqual(report["total_parents"], 7)
        self.assertEqual(report["reported_parents"], 3)
        self.assertEqual(report["parent_statuses"], {"COMPLETED": 1, "PAUSED": 1, "SKIPPED_SATURATED": 1})
        self.assertEqual(report["tasks"]["a"]["current_parents"], ["2", "3"])
        self.assertEqual(report["tasks"]["c"]["current_parents"], ["6"])
        self.assertEqual(before, self.file_state())
        file.write_text("{}")
        self.cli("progress_dashboard.py", file, error="Cannot read runner progress")


if __name__ == "__main__":
    unittest.main()
