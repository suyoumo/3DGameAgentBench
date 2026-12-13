from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_DIR = REPO_ROOT / "scripts" / "hardbench_release"
for _p in (str(REPO_ROOT), str(RELEASE_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.services.lean_assertion import cartographer as C  # noqa: E402
import run_smart_source_unlock_v31 as S2  # noqa: E402


def test_prepare_clean_source_includes_local_js_and_skips_vendor(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "index.html").write_text(
        '<!doctype html><html><body><canvas id="c"></canvas>'
        '<script src="three.min.js"></script>'
        '<script src="game.js?v=1"></script>'
        '</body></html>',
        encoding="utf-8",
    )
    (game_dir / "three.min.js").write_text("window.THREE_VENDOR_MARKER = 1;\n", encoding="utf-8")
    (game_dir / "game.js").write_text("const playerSpeed = 42;\nfunction jump() { return true; }\n", encoding="utf-8")

    out = C._prepare_clean_source(game_dir / "index.html")
    assert "=== FILE: index.html ===" in out
    assert "=== FILE: game.js ===" in out
    assert "playerSpeed = 42" in out
    assert "THREE_VENDOR_MARKER" not in out


def test_prepare_clean_source_fallback_scans_js_for_thin_html(tmp_path: Path) -> None:
    game_dir = tmp_path / "thin"
    (game_dir / "src").mkdir(parents=True)
    (game_dir / "libs").mkdir(parents=True)
    (game_dir / "index.html").write_text("<html><body><div id='app'></div></body></html>", encoding="utf-8")
    (game_dir / "src" / "main.js").write_text("const arenaState = { score: 0 };\n", encoding="utf-8")
    (game_dir / "libs" / "helper.js").write_text("const LIB_SHOULD_SKIP = 1;\n", encoding="utf-8")

    out = C._prepare_clean_source(game_dir / "index.html")
    assert "=== FILE: src/main.js ===" in out
    assert "arenaState" in out
    assert "LIB_SHOULD_SKIP" not in out


def test_prepare_clean_source_single_file_backward_compat(tmp_path: Path) -> None:
    html = tmp_path / "index.html"
    html.write_text("<html><script>const score = 10;</script></html>", encoding="utf-8")
    out = C._prepare_clean_source(html)
    assert "=== FILE:" not in out
    assert "1: <html><script>const score = 10;</script></html>" in out


def test_call_openai_json_kimi_temperature_and_ua() -> None:
    captured: list[tuple[dict, dict]] = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self) -> bytes:
            return json.dumps({"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}], "usage": {}}).encode()

    def _fake_urlopen(req, timeout=0):
        captured.append((json.loads(req.data.decode("utf-8")), dict(req.header_items())))
        return _FakeResp()

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        C._call_openai_json_once_sync(
            base_url="https://api.kimi.com/coding/v1",
            api_key="k",
            model="kimi-for-coding",
            system_prompt="sys",
            user_text="usr",
            images=[],
            effort="high",
            temperature=0.0,
        )
        C._call_openai_json_once_sync(
            base_url="https://api.minimax.io/v1",
            api_key="k",
            model="MiniMax-M4",
            system_prompt="sys",
            user_text="usr",
            images=[],
            effort="high",
            temperature=0.0,
        )

    kimi_payload, kimi_hdrs = captured[0]
    mm_payload, mm_hdrs = captured[1]
    assert kimi_payload["temperature"] == 1.0
    assert mm_payload["temperature"] == 0.0
    assert kimi_hdrs.get("User-agent") == "claude-code/1.0"
    assert mm_hdrs.get("User-agent") == "claude-code/1.0"


def test_run_task_cartographer_preserves_backward_compatible_defaults() -> None:
    sig = inspect.signature(C.run_task_cartographer)
    assert sig.parameters["browser_sem"].default is None
    assert sig.parameters["step1_cache_dir"].default is None
    assert sig.parameters["max_traj_repairs"].default == 12
    assert sig.parameters["max_ev_repairs"].default == 3


def test_load_runtime_context_clean_tier2_exact_parent_match(tmp_path: Path) -> None:
    ra_root = tmp_path / "stage1_route_a_v5"
    sc1 = ra_root / "m1" / "T003" / "scenarios" / "S_C1_10"
    sc2 = ra_root / "m1" / "T003" / "scenarios" / "S_C1_1"
    sc1.mkdir(parents=True)
    sc2.mkdir(parents=True)

    (sc1 / "evidence_pack.json").write_text(
        json.dumps({
            "scenario_id": "S_C1_10",
            "atom_ids": ["T003.cp9.C1#10.a01"],
            "shots": [],
            "probe_samples": [{"tag": "p10"}],
        }),
        encoding="utf-8",
    )
    (sc2 / "evidence_pack.json").write_text(
        json.dumps({
            "scenario_id": "S_C1_1",
            "atom_ids": ["T003.cp9.C1#1.a02"],
            "shots": [],
            "probe_samples": [{"tag": "p1"}],
        }),
        encoding="utf-8",
    )

    batch = [{"atom_id": "T003.cp9.C1#1.a01", "parent_id": "C1#1"}]
    txt, _imgs, _manifest, tier = S2.load_runtime_context_clean([ra_root / "m1" / "T003"], batch)
    assert tier == "exact_or_parent"
    assert "S_C1_1" in txt
    assert "S_C1_10" not in txt

    # Negative check: C1#1 must not match C1#10 when S_C1_1 is absent
    sc2_only_batch = [{"atom_id": "T003.cp9.C1#2.a01", "parent_id": "C1#2"}]
    txt2, _imgs2, _manifest2, tier2 = S2.load_runtime_context_clean([ra_root / "m1" / "T003"], sc2_only_batch)
    assert tier2 == "none_boot_only"
    assert txt2 == ""
