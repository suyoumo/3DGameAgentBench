"""Shared browser launch policy for Arena hosts, plugins, and copied tools."""

import logging
import os
import sys
from pathlib import Path


log = logging.getLogger(__name__)

_MACOS_CHROME_FOR_TESTING_PATTERNS = (
    "chromium-*/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "chromium-*/chrome-mac/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
)
_MACHO_MAGICS = {
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
}
_UNATTENDED_WRAPPER = b"""#!/bin/sh
# Arena wrapper: keep direct agent launches non-interactive on macOS.
exec "$(dirname "$0")/Google Chrome for Testing.real" --password-store=basic --use-mock-keychain "$@"
"""


def prepare_chrome_for_testing_unattended(cache_root: Path | None = None) -> int:
    """Wrap Playwright's full macOS Chrome so direct DSH launches stay unattended."""
    if sys.platform != "darwin":
        return 0
    root = cache_root or Path.home() / "Library" / "Caches" / "ms-playwright"
    updated = 0
    for pattern in _MACOS_CHROME_FOR_TESTING_PATTERNS:
        for executable in root.glob(pattern):
            real = executable.with_name(f"{executable.name}.real")
            temporary = executable.with_name(f".{executable.name}.arena-{os.getpid()}")
            try:
                if executable.is_symlink():
                    log.warning("skipping symlinked Chrome for Testing executable: %s", executable)
                    continue
                with executable.open("rb") as stream:
                    magic = stream.read(4)
                if magic in _MACHO_MAGICS:
                    os.replace(executable, real)
                elif not real.is_file():
                    log.warning("skipping unsupported Chrome for Testing executable: %s", executable)
                    continue
                if executable.is_file() and executable.read_bytes() == _UNATTENDED_WRAPPER:
                    continue
                temporary.write_bytes(_UNATTENDED_WRAPPER)
                temporary.chmod(0o755)
                os.replace(temporary, executable)
                updated += 1
            except OSError:
                log.warning("could not prepare Chrome for Testing: %s", executable, exc_info=True)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
    if updated:
        log.info("prepared %d Chrome for Testing executable(s) for unattended DSH use", updated)
    return updated


def browser_launch_args(enabled: bool | None = None) -> list[str]:
    if enabled is None:
        enabled = os.environ.get("ARENA_PLAYWRIGHT_GPU", "1").lower() not in {"0", "false", "no"}
    platform_args = (
        ["--password-store=basic", "--use-mock-keychain"]
        if sys.platform == "darwin"
        else []
    )
    if not enabled:
        return platform_args
    common = ["--enable-gpu", "--ignore-gpu-blocklist", "--enable-unsafe-webgpu"]
    if sys.platform == "darwin":
        return [*platform_args, "--use-gl=angle", "--use-angle=metal", *common]
    if sys.platform.startswith("linux"):
        return ["--use-gl=angle", "--use-angle=gl", "--enable-features=Vulkan", *common]
    return common
