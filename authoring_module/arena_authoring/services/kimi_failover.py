"""Kimi quota-failure signals shared by the ACP provider and the execution layer.

Key rotation itself lives in the local kimicode failover proxy
(claude_continue/kimicode): the CLI's model requests carry KIMI_BASE_URL +
KIMI_API_KEY pointing at that proxy, which owns the real keys and swaps them
per request without touching the ACP conversation.  A quota error therefore
only reaches Arena when *both* keys are marked exhausted.  Recovery is:
``kimicode reset`` (clears the exhausted markers so the proxy can probe the
upstream quota windows again) after a bounded wait, then retry the same
native session.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .owned_process import OwnedProcessSpec, run_owned_process

# Mirrors the kimicode proxy's explicit-quota markers (generic 429 rate-limit
# text is deliberately excluded: those must exhaust the normal retry budget,
# not trigger key resets).  ``kimicode_all_keys_exhausted`` is the proxy's own
# local response once no key remains.
_QUOTA_MARKERS = (
    re.compile(r"insufficient[_\s-]?quota", re.IGNORECASE),
    re.compile(r"quota[_\s-]?(?:exceeded|exhausted|depleted)", re.IGNORECASE),
    re.compile(r"billing[_\s-]?(?:hard[_\s-]?limit|limit[_\s-]?reached)", re.IGNORECASE),
    re.compile(r"(?:insufficient|not enough)[_\s-]?(?:balance|credit)", re.IGNORECASE),
    re.compile(r"you(?:'|’)?ve reached your .{0,24}usage limit", re.IGNORECASE),
    re.compile(r"quota will be refreshed", re.IGNORECASE),
    re.compile(r"(?:额度|配额|余额).{0,12}(?:不足|耗尽|用尽|已达|上限)"),
    re.compile(r"(?:用量|使用量).{0,12}(?:不足|耗尽|用尽|已达|上限)"),
    re.compile(r"kimicode_all_keys_exhausted", re.IGNORECASE),
)


def quota_signal(text: str) -> bool:
    """True when a harness/stderr/error text explicitly reports quota exhaustion."""
    if not text:
        return False
    return any(marker.search(text) for marker in _QUOTA_MARKERS)


async def reset_failover_state() -> bool:
    """Best-effort ``kimicode reset`` so the proxy re-probes both keys.

    Returns True when the command ran and exited cleanly; callers proceed with
    the retry regardless, because a missing or failing reset only means the
    proxy keeps its exhausted markers until a later cycle clears them.
    """
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    if "PATH" not in env:
        return False
    try:
        result = await run_owned_process(OwnedProcessSpec(
            binary="kimicode",
            argv=("reset",),
            cwd=Path.cwd(),
            env=env,
            stdin=b"",
            wall_timeout_seconds=30,
            log_max_bytes=4096,
        ))
    except (OSError, RuntimeError):
        return False
    return result.exit_code == 0
