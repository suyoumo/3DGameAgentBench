import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from arena_authoring.services import browser_preflight


class BrowserPreflightTests(unittest.TestCase):
    def _validate(self, html: str, assets: dict[str, str] | None = None) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "index.html").write_text(html, encoding="utf-8")
            for relative, content in (assets or {}).items():
                path = workspace / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            asyncio.run(browser_preflight.validate_workspace(workspace, settle_ms=100))

    def test_local_game_boots_without_network(self):
        self._validate(
            "<!doctype html><canvas id='game'></canvas><script src='assets/game.js'></script>",
            {"assets/game.js": "document.querySelector('#game').dataset.ready = 'yes';"},
        )

    def test_uncaught_startup_error_fails(self):
        with self.assertRaisesRegex(browser_preflight.BrowserPreflightError, "browser_startup_failed"):
            self._validate("<!doctype html><script>throw new Error('boot failed')</script>")

    def test_runtime_external_request_fails(self):
        with self.assertRaisesRegex(browser_preflight.BrowserPreflightError, "external_url_forbidden"):
            self._validate("<!doctype html><script>fetch('https://example.invalid/asset.json')</script>")

    def test_runtime_missing_local_module_fails(self):
        with self.assertRaisesRegex(browser_preflight.BrowserPreflightError, "local_dependency_missing"):
            self._validate("<!doctype html><script type='module' src='missing.js'></script>")

    @unittest.skipIf(os.name == "nt", "ordinary Windows CI users cannot create symlinks")
    def test_symlinked_resource_is_rejected_before_the_preview_server_starts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "index.html").write_text(
                "<!doctype html><script src='outside.js'></script>", encoding="utf-8",
            )
            outside = root / "outside.js"
            outside.write_text("window.secret = true", encoding="utf-8")
            (workspace / "outside.js").symlink_to(outside)
            with self.assertRaisesRegex(
                browser_preflight.BrowserPreflightError, "local_dependency_missing",
            ):
                asyncio.run(browser_preflight.validate_workspace(workspace, settle_ms=100))


if __name__ == "__main__":
    unittest.main()
