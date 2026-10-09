import asyncio
import json

import pytest

from app.services.scene_harness import invoke_json


def test_model_timeout_preserves_live_log_and_process_diagnostics(tmp_path, monkeypatch):
    (tmp_path / "request.json").write_text("{}")
    process = None

    async def launch(*args, **kwargs):
        nonlocal process
        class Process:
            pid = 1234
            returncode = None

            async def communicate(self, payload):
                kwargs["stdout"].write(b"waiting for model service\n")
                kwargs["stdout"].flush()
                await asyncio.Event().wait()

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return self.returncode

        process = Process()
        return process

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    with pytest.raises(TimeoutError, match="decomposition model call timed out"):
        asyncio.run(invoke_json(tmp_path, "Return JSON", "decomposition", "codex+gpt-6-astra", .01, data_only=True))
    assert process.returncode == -9
    assert "waiting for model service" in (tmp_path / "decomposition.log").read_text()
    record = json.loads((tmp_path / "decomposition-process.json").read_text())
    assert record["status"] == "timeout"
    assert record["pid"] == 1234
    assert record["finished_unix"] >= record["started_unix"]
