"""Judge transport must preserve evidence while excluding unrelated build output rules."""
import asyncio
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.services.judge_provenance import verify_invocation
from app.services.scene_harness import InvalidAttempt, invoke_json
from app.services.scene_payload import compact_judgment_material, restore_request_material


def read_material(prompt):
    return json.loads(prompt[prompt.index('{"request.json":'):])


def test_identical_task_text_is_reversible_without_changing_frozen_specification():
    text = "完整原题与边界条件。\n" * 200
    request = {"task_prompt": text, "rubric_specification": {
        "input": {"task_prompt": text}, "parents": [{"id": "C1#1", "text": "原始父项"}]}}
    original = {"request.json": request, "runtime.json": [{"id": "s", "events": []}]}
    before = deepcopy(original)
    result = compact_judgment_material(original)
    assert original == before
    assert result["request.json"]["rubric_specification"] == request["rubric_specification"]
    assert "task_prompt" not in result["request.json"]
    assert result["request_text_aliases"]["task_prompt"] == "rubric_specification.input.task_prompt"
    restored = dict(result["request.json"], task_prompt=result["request.json"]["rubric_specification"]["input"]["task_prompt"])
    assert restored == request
    assert len(json.dumps(result)) < len(json.dumps(original))
    assert compact_judgment_material(result) == result


@pytest.mark.parametrize("other", ["different", "trailing-space", "missing", "null"])
def test_distinct_or_missing_task_text_is_never_silently_merged(other):
    text = "原始题面" * 1000
    source = {"input": {}}
    if other != "missing":
        source["input"]["task_prompt"] = {"different": "另一段" * 1000,
                                         "trailing-space": text + " ", "null": None}[other]
    material = {"request.json": {"task_prompt": text, "rubric_specification": source}}
    assert compact_judgment_material(material) is material


@pytest.mark.parametrize("backend", ["api", "codex"])
@pytest.mark.parametrize("phase", ["judgment", "batch", "build", "review", "authoring"])
def test_real_request_uses_phase_schema_and_lossless_image_aliases(tmp_path, monkeypatch, backend, phase):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<html>original game</html>")
    screenshots = tmp_path / "screenshots"
    screenshots.mkdir()
    contents = [b"same initial frame", b"same initial frame", b"new post-input frame", b"same initial frame"]
    paths = []
    for index, content in enumerate(contents):
        path = screenshots / f"{index}.png"
        path.write_bytes(content)
        paths.append(path)
    request = {"entry": "index.html", "task_prompt": "exact task " * 1000,
               "rubric_specification": {"input": {"task_prompt": "exact task " * 1000}}}
    plan = {"scenarios": [{"id": "s", "depends_on": []}]}
    runtime = [{"id": "s", "events": [{"t_ms": i * 100, "screenshot": f"screenshots/{i}.png",
                                     "state": {"phase": "ready" if i < 2 else "serve"}}
                                    for i in range(4)]}]
    schema = {"title": "Plan", "required": ["insertions", "scenarios"]}
    for filename, value in [("request", request), ("plan", plan), ("runtime", runtime), ("schema", schema)]:
        (tmp_path / f"{filename}.json").write_text(json.dumps(value))
    before = {path.name: path.read_bytes() for path in tmp_path.glob("*.json")}
    sent = {}
    response = {"valid": True, "scenarios": [{"id": "s"}]}

    if backend == "api":
        monkeypatch.setenv("JUDGE_API_KEY", "offline-projection-test")
        monkeypatch.setenv("JUDGE_USE_CURL", "0")
        def receive(request, **kwargs):
            payload = json.loads(request.data)
            content = payload["messages"][1]["content"]
            sent["material"] = read_material(content[0]["text"])
            import base64
            sent["images"] = [base64.b64decode(part["image_url"]["url"].split(",", 1)[1]) for part in content[1:]]
            return io.BytesIO(json.dumps({"model": "deepseek-flash", "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(response)}}]}).encode())
        monkeypatch.setattr("urllib.request.urlopen", receive)
        harness = "deepseek-api+deepseek-flash"
    else:
        async def launch(*args, **kwargs):
            output = Path(args[args.index("--output-last-message") + 1])
            sent["images"] = [Path(args[i + 1]).read_bytes() for i, arg in enumerate(args) if arg == "--image"]
            class Process:
                pid, returncode = 4321, 0
                async def communicate(self, payload):
                    sent["material"] = read_material(payload.decode())
                    output.write_text(json.dumps(response))
                    return b"", b""
            return Process()
        monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
        monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                            AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
        monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
        harness = "codex+gpt-6-astra"
    name = "judgment-001" if phase == "batch" else "decomposition" if phase == "authoring" else phase
    asyncio.run(invoke_json(tmp_path, "Follow this phase's output definition.", name, harness, 60,
                           scenario_ids=["s"] if phase == "batch" else None, data_only=phase == "authoring"))
    material = sent["material"]
    judgment = phase in {"judgment", "batch"}
    assert ("schema.json" in material) is not judgment
    if judgment:
        assert material["runtime.json"] == runtime
        assert material["plan.json"] == plan
        assert material["screenshot_files"] == ["screenshots/0.png", "screenshots/2.png"]
        assert material["screenshot_aliases"] == {"screenshots/1.png": "screenshots/0.png",
                                                 "screenshots/3.png": "screenshots/0.png"}
        assert sent["images"] == [contents[0], contents[2]]
        # Every original timed observation still resolves to exactly its original bytes.
        mapping = dict(zip(material["screenshot_files"], sent["images"]))
        for event, original in zip(material["runtime.json"][0]["events"], contents, strict=True):
            path = event["screenshot"]
            assert mapping[material["screenshot_aliases"].get(path, path)] == original
        assert "task_prompt" not in material["request.json"]
    else:
        assert material["schema.json"] == schema
        assert restore_request_material(material)["request.json"] == request
        assert not sent["images"]
    assert all((tmp_path / name).read_bytes() == raw for name, raw in before.items())
    if backend == "api":
        invocation, = (tmp_path / "invocations").iterdir()
        verified = verify_invocation(invocation)
        assert verified["parsed"] == response
        assert [image["sha256"] for image in verified["process"]["images"]] == [
            hashlib.sha256(raw).hexdigest() for raw in sent["images"]]


@pytest.mark.parametrize("counts", [(30, 30), (49,)])
def test_batch_capacity_matches_sent_projection_without_bypassing_capture_limit(tmp_path, monkeypatch, counts):
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    (tmp_path / "screenshots").mkdir()
    request = {"entry": "index.html"}
    runtime = []
    for index, count in enumerate(counts):
        events = []
        for number in range(count):
            path = f"screenshots/{index}-{number:02}.png"
            (tmp_path / path).write_bytes(b"identical bytes across every observation and scenario")
            events.append({"screenshot": path, "t_ms": number * 100, "state": {"scenario": index}})
        runtime.append({"id": f"s{index}", "events": events})
    (tmp_path / "request.json").write_text(json.dumps(request))
    (tmp_path / "runtime.json").write_text(json.dumps(runtime))
    calls = []

    async def launch(*args, **kwargs):
        output = Path(args[args.index("--output-last-message") + 1])
        images = [Path(args[i + 1]) for i, arg in enumerate(args) if arg == "--image"]
        class Process:
            pid, returncode = 4321, 0
            async def communicate(self, payload):
                text = payload.decode()
                material = read_material(text)
                calls.append((material, text, images))
                assert text.count("All relevant files are supplied below as DATA.") == 1
                output.write_text(json.dumps({"valid": True, "scenarios": [
                    {"id": sid, "checks": []} for sid in material["judgment_scope"]]}))
                return b"", b""
        return Process()
    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    if counts == (49,):
        with pytest.raises(InvalidAttempt, match="scenario exceeds the judgment image budget"):
            asyncio.run(invoke_json(tmp_path, "Judge", "judgment", "codex+gpt-6-astra", 60))
        assert not calls
        return
    result = asyncio.run(invoke_json(tmp_path, "Judge", "judgment", "codex+gpt-6-astra", 60))
    assert [row["id"] for row in result["scenarios"]] == ["s0", "s1"]
    assert len(calls) == 2
    capacity = json.loads((tmp_path / "judgment-capacity.json").read_text())
    for material, text, images in calls:
        scope = material["judgment_scope"]
        measured, = [row for row in capacity["batches"] if row["scenarios"] == scope]
        assert measured["prompt_chars"] == len(text)
        assert measured["images"] == 30  # Acquisition limit, before attachment sharing.
        assert len(images) == len(material["screenshot_files"]) == 1
        original, = [row for row in runtime if row["id"] in scope]
        assert material["runtime.json"] == [original]
        assert len(material["screenshot_aliases"]) == 29
        for event in original["events"]:
            path = event["screenshot"]
            resolved = material["screenshot_aliases"].get(path, path)
            assert resolved == material["screenshot_files"][0]
            assert (tmp_path / path).read_bytes() == images[0].read_bytes()
