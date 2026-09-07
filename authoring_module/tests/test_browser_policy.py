import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from arena_authoring import config
from arena_authoring.services import browser, dsh_web


class BrowserPolicyTests(unittest.TestCase):
    def test_dsh_wrapper_makes_direct_chrome_launches_unattended(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            executable = (
                root
                / "chromium-1234"
                / "chrome-mac-arm64"
                / "Google Chrome for Testing.app"
                / "Contents"
                / "MacOS"
                / "Google Chrome for Testing"
            )
            executable.parent.mkdir(parents=True)
            payload = b"\xcf\xfa\xed\xfe" + b"fake-mach-o"
            executable.write_bytes(payload)

            with patch.object(browser.sys, "platform", "darwin"):
                self.assertEqual(browser.prepare_chrome_for_testing_unattended(root), 1)
                self.assertEqual(browser.prepare_chrome_for_testing_unattended(root), 0)

            wrapper = executable.read_bytes()
            self.assertIn(b"--password-store=basic", wrapper)
            self.assertIn(b"--use-mock-keychain", wrapper)
            self.assertTrue(executable.stat().st_mode & 0o100)
            self.assertEqual(executable.with_name(f"{executable.name}.real").read_bytes(), payload)

    def test_macos_always_uses_unattended_keychain_flags(self):
        expected = {"--password-store=basic", "--use-mock-keychain"}
        with patch.object(browser.sys, "platform", "darwin"):
            self.assertTrue(expected.issubset(browser.browser_launch_args(enabled=True)))
            self.assertEqual(set(browser.browser_launch_args(enabled=False)), expected)

        with (
            patch.object(config.sys, "platform", "darwin"),
            patch.object(config.settings, "playwright_gpu", False),
        ):
            self.assertEqual(set(config.browser_launch_args()), expected)

    def test_linux_does_not_receive_macos_keychain_flags(self):
        with patch.object(browser.sys, "platform", "linux"):
            args = browser.browser_launch_args(enabled=True)
        self.assertNotIn("--use-mock-keychain", args)
        self.assertNotIn("--password-store=basic", args)


class DshBrowserPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_execution_client_prepares_direct_chrome_launches(self):
        manager = dsh_web._DshWebServiceManager()
        client = object()
        manager._client = client
        with (
            patch.object(manager, "_probe", new=AsyncMock(return_value=True)),
            patch.object(dsh_web, "prepare_chrome_for_testing_unattended") as prepare,
        ):
            self.assertIs(await manager.client(spawn=True), client)
        prepare.assert_called_once_with()
