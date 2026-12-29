import asyncio
import json
from pathlib import Path

import pytest

from scripts import capture_rubric_discovery as discovery


@pytest.mark.parametrize("defect", ["default_three", "wrong_count", "duplicate_label", "blank_label",
                                    "duplicate_entry", "missing_entry", "invalid_checkpoint"])
def test_capture_rejects_invalid_cohort_before_browser_or_output(tmp_path, monkeypatch, defect):
    entries = []
    for index in range(3):
        entry = tmp_path / f"game-{index}.html"
        entry.write_text(f"native game {index}")
        entries.append({"label": f"private-{index}", "entry": str(entry)})
    mode, checkpoint = "three_candidate_exploratory", 2
    if defect == "default_three":
        mode = "five_candidate"
    elif defect == "wrong_count":
        entries.pop()
    elif defect == "duplicate_label":
        entries[1]["label"] = entries[0]["label"]
    elif defect == "blank_label":
        entries[0]["label"] = " "
    elif defect == "duplicate_entry":
        entries[1]["entry"] = entries[0]["entry"]
    elif defect == "missing_entry":
        entries[0]["entry"] += ".missing"
    else:
        checkpoint = 0
    def unexpected_browser():
        raise AssertionError("invalid cohort must be rejected before starting browser")
    monkeypatch.setattr(discovery, "async_playwright", unexpected_browser)
    output = tmp_path / "capture"
    with pytest.raises(ValueError):
        asyncio.run(discovery.capture(entries, output, checkpoint, discovery_mode=mode))
    assert not output.exists()


@pytest.mark.parametrize("count,mode", [(5, "five_candidate"), (3, "three_candidate_exploratory")])
def test_capture_uses_same_native_observation_scope_and_preserves_entry_sources(tmp_path, monkeypatch, count, mode):
    entries, records = [], []
    for index in range(count):
        entry = tmp_path / f"game-{index}.html"
        entry.write_text(f"native game {index}")
        entries.append({"label": f"private-model-{index}", "entry": str(entry)})
    before = {item["entry"]: Path(item["entry"]).read_bytes() for item in entries}
    class Page:
        def on(self, name, callback):
            assert name == "pageerror"
        async def goto(self, url, **kwargs):
            assert url.startswith("http://127.0.0.1:")
            records.append(("load", kwargs))
        async def wait_for_timeout(self, wait):
            records.append(("wait", wait))
        async def screenshot(self, *, path):
            Path(path).write_bytes(b"PNG initial view")
        def locator(self, selector):
            assert selector == "body"
            return self
        async def inner_text(self):
            return "Initial rendered game text"
    class Context:
        async def new_page(self):
            return Page()
        async def close(self):
            records.append(("close_context", True))
    class Browser:
        async def new_context(self, **kwargs):
            records.append(("context", kwargs))
            return Context()
        async def close(self):
            records.append(("close_browser", True))
        async def launch(self, **kwargs):
            assert kwargs == {"headless": True}
            return self
    class API:
        chromium = Browser()
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
    class Server:
        server_port = 12345
        def __init__(self, address, handler):
            assert address == ("127.0.0.1", 0)
        def serve_forever(self):
            pass
        def shutdown(self):
            pass
        def server_close(self):
            pass
    monkeypatch.setattr(discovery, "async_playwright", API)
    monkeypatch.setattr(discovery, "ThreadingHTTPServer", Server)
    output = tmp_path / "capture"
    candidates = asyncio.run(discovery.capture(entries, output, 2, discovery_mode=mode))
    assert [item["label"] for item in candidates] == [item["label"] for item in entries]
    assert before == {item["entry"]: Path(item["entry"]).read_bytes() for item in entries}
    for candidate in candidates:
        assert {sample["checkpoint"] for sample in candidate["files"]} == {2}
        assert {sample["kind"] for sample in candidate["files"]} == {"source", "image", "observation"}
        observation = json.loads(Path(candidate["files"][-1]["path"]).read_text())
        assert observation["not_a_gameplay_verdict"] is True
        assert observation["viewport"] == [1280, 720]
        assert "no input or bridge" in observation["capture"]
    assert records.count(("wait", 1500)) == count
    assert records.count(("context", {"viewport": {"width": 1280, "height": 720}})) == count
    assert records.count(("close_context", True)) == count
    manifest = json.loads((output / "capture-manifest.json").read_text())
    assert manifest["candidate_count"] == count and manifest["discovery_mode"] == mode
    assert manifest["checkpoints"] == [2] and manifest["formal_ranking_ready"] is False
    assert manifest["not_a_gameplay_verdict"] is True
    assert "private-model" not in (output / "capture-manifest.json").read_text()


def test_capture_cli_passes_explicit_exploratory_mode_and_reports_scope(tmp_path, monkeypatch, capsys):
    path = tmp_path / "entries.json"
    entries = [{"label": f"model-{index}", "entry": f"game-{index}.html"} for index in range(3)]
    path.write_text(json.dumps(entries))
    async def capture(actual_entries, output, checkpoint, *, discovery_mode):
        assert actual_entries == entries and checkpoint == 7
        assert discovery_mode == "three_candidate_exploratory"
        return actual_entries
    monkeypatch.setattr(discovery, "capture", capture)
    monkeypatch.setattr("sys.argv", ["capture_rubric_discovery.py", "--entries", str(path),
        "--output", str(tmp_path / "output"), "--checkpoint", "7",
        "--discovery-mode", "three_candidate_exploratory"])
    discovery.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["candidates"] == 3 and summary["checkpoint"] == 7
    assert summary["formal_ranking_ready"] is False and summary["not_a_gameplay_verdict"] is True
