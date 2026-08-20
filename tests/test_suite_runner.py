import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services import suite_runner


class SuiteRunnerEncodingTests(unittest.TestCase):
    def test_catalog_and_detail_read_utf8_independent_of_windows_locale(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            suite_dir = root / "utf8-suite"
            suite_dir.mkdir()
            (suite_dir / "suite.json").write_text(
                json.dumps({
                    "name": "UTF-8 — 中文",
                    "description": "箭头键移动",
                    "prompts": [{"prompt": "创建场景"}],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            with patch.object(suite_runner, "BENCHMARKS_DIR", root):
                catalog = suite_runner.list_suites()
                detail = suite_runner.get_suite("utf8-suite")

        self.assertEqual(catalog[0]["name"], "UTF-8 — 中文")
        self.assertEqual(detail["description"], "箭头键移动")
