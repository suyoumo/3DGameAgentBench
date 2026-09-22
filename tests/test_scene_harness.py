import asyncio
import json
from pathlib import Path

import pytest

from app.services.scene_harness import (
    InvalidAttempt, Plan, aggregate, apply_insertions, evaluate_scenes,
    judgment_batches, merge_judgments,
)
from app.services.scoring import score_run


def candidate():
    return {"summary": "fixture", "scenarios": [
        {"id": "move", "criterion_id": "C1", "goal": "ready", "tests": "movement",
         "forbidden": ["set tested position"], "source_evidence": ["index.html:1"],
         "actions": [{"kind": "press", "key": "ArrowRight"}]}]}


def test_source_bundle_excludes_alternate_build_but_keeps_linked_pages(tmp_path):
    from app.services.scene_harness import source_bundle, digest_files
    files = {
        "index.html": '<iframe src="child.html"></iframe><script src="game.js"></script>',
        "child.html": '<a href="grandchild.html">next</a>',
        "grandchild.html": "child scene",
        "game.js": 'const next = "dynamic.html";',
        "dynamic.html": "dynamic scene",
        "alternate.html": "x" * 1_600_000,
        "build.mjs": 'import fs from "node:fs"; fs.writeFileSync("alternate.html", "build");',
        "three.module.js": "engine",
    }
    for name, content in files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    original = digest_files(tmp_path)
    sources, omitted = source_bundle(tmp_path, "index.html")
    assert set(sources) == {"index.html", "child.html", "grandchild.html", "game.js", "dynamic.html"}
    assert omitted == {"alternate.html": "unreferenced_alternate_html",
                       "build.mjs": "node_build_tool", "three.module.js": "engine_library"}
    assert digest_files(tmp_path) == original
    (tmp_path / "game.js").write_text('location.href="alternate.html"', encoding="utf-8")
    with pytest.raises(InvalidAttempt, match="budget"):
        source_bundle(tmp_path, "index.html")


def test_judgment_batches_keep_all_images_and_scenarios():
    runtime = [{"id": str(i), "events": [{"screenshot": f"{i}-{j}.png"} for j in range(n)]}
               for i, n in enumerate([50, 30, 0, 33])]
    batches = judgment_batches(runtime)
    assert batches == [["0", "1", "2"], ["3"]]
    verdicts = [{"valid": True, "scenarios": [
        {"id": i, "status": "PASS", "reasoning": "evidence"} for i in batch]}
        for batch in batches]
    merged = merge_judgments(batches, verdicts)
    assert len(merged["scenarios"]) == 4
    verdicts[1]["valid"] = False
    with pytest.raises(InvalidAttempt):
        merge_judgments(batches, verdicts)
    verdicts[1] = {"valid": True, "scenarios": []}
    with pytest.raises(InvalidAttempt):
        merge_judgments(batches, verdicts)
    with pytest.raises(InvalidAttempt):
        judgment_batches(runtime, limit=40)


def test_large_judgment_supplies_every_image_once(tmp_path, monkeypatch):
    from app.services.scene_harness import invoke_json, JUDGE_PROMPT
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))
    (tmp_path / "screenshots").mkdir()
    runtime = []
    for name, size in [("first", 60), ("second", 53)]:
        events = []
        for index in range(size):
            filename = f"screenshots/{name}-{index}.png"
            (tmp_path / filename).write_bytes(b"image")
            events.append({"screenshot": filename})
        runtime.append({"id": name, "events": events})
    (tmp_path / "runtime.json").write_text(json.dumps(runtime))
    received = []

    async def launch(*args, **kwargs):
        output = Path(args[args.index("--output-last-message") + 1])
        images = [args[i + 1] for i, arg in enumerate(args) if arg == "--image"]
        received.extend(images)
        class Process:
            returncode = 0
            async def communicate(self, prompt):
                # The JSON material is the final prompt component.
                material = json.loads('{"request.json":' + prompt.decode().split('{"request.json":', 1)[1])
                assert len(material["screenshot_files"]) == len(images)
                assert "ignore ms" in material["driver_contract"]["ms"]
                output.write_text(json.dumps({"valid": True, "scenarios": [
                    {"id": sid, "status": "PASS", "reasoning": "actual evidence"}
                    for sid in material["judgment_scope"]]}))
                return b"", b""
        return Process()

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    verdict = asyncio.run(invoke_json(tmp_path, JUDGE_PROMPT, "judgment", "codex+gpt-5.6-sol", 60))
    assert [row["id"] for row in verdict["scenarios"]] == ["first", "second"]
    assert len(received) == len(set(received)) == 113
    manifest = json.loads((tmp_path / "judgment-request.json").read_text())
    assert len(json.loads(manifest["prompt"])) == 2


def test_additive_only_and_path_containment(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    html = game / "index.html"
    original = "<script>(()=>{let n=0;/*anchor*/})();</script>"
    html.write_text(original)
    raw = candidate()
    raw["insertions"] = [{"path": "index.html", "before": "/*anchor*/",
                          "code": "window.__evalHarness={read:()=>n};", "rationale": "expose closure"}]
    apply_insertions(game, Plan.model_validate(raw))
    assert "let n=0;window.__evalHarness" in html.read_text()
    assert "/*anchor*/})();" in html.read_text()
    raw["insertions"][0]["path"] = "../outside.js"
    with pytest.raises(InvalidAttempt, match="unsafe"):
        apply_insertions(game, Plan.model_validate(raw))
    raw["insertions"][0]["path"] = "index.html"
    raw["insertions"][0]["before"] = "no such anchor"
    with pytest.raises(InvalidAttempt, match="unique"):
        apply_insertions(game, Plan.model_validate(raw))


def test_coverage_dependencies_and_no_test_js():
    raw = candidate()
    plan = Plan.model_validate(raw)
    plan.check_coverage([{"id": "C1"}])
    with pytest.raises(InvalidAttempt):
        plan.check_coverage([{"id": "C2"}])
    raw["scenarios"][0]["depends_on"] = ["move"]
    with pytest.raises(InvalidAttempt):
        Plan.model_validate(raw).check_coverage([{"id": "C1"}])
    raw["scenarios"][0]["actions"] = [{"kind": "eval"}]
    with pytest.raises(ValueError):
        Plan.model_validate(raw)


def test_insertion_preserves_original_bytes_and_line_endings(tmp_path):
    original = b"<script>\r\nlet x=0;\r\n/*anchor*/\r\n</script>"
    (tmp_path / "index.html").write_bytes(original)
    raw = candidate()
    raw["insertions"] = [{"path": "index.html", "before": "/*anchor*/\n</script>",
                          "code": "window.read=()=>x;", "rationale": "read"}]
    apply_insertions(tmp_path, Plan.model_validate(raw))
    assert (tmp_path / "index.html").read_bytes().replace(b"window.read=()=>x;\n", b"") == original


def test_parent_weights_and_undiscover_not_fail():
    rows = [{"criterion_id": "a", "passed": True, "evidence_type": "scene_harness"},
            {"criterion_id": "b", "passed": False, "evidence_type": "scene_harness"},
            {"criterion_id": "c", "passed": False, "evidence_type": "undiscover"}]
    outcome, _ = score_run([{"id": "a", "weight": 3}, {"id": "b"}, {"id": "c"}], rows)
    assert outcome.score == .75
    assert outcome.judged == 2 and outcome.declared == 3
    assert outcome.not_evaluated == ["c"]
    outcome, _ = score_run([{"id": "c"}], rows[2:])
    assert outcome.score is None and outcome.judged == 0


def test_missing_prerequisite_propagates_fail_without_changing_weights():
    raw = candidate()
    raw["scenarios"].append({**raw["scenarios"][0], "id": "child", "depends_on": ["move"]})
    plan = Plan.model_validate(raw)
    verdict = {"valid": True, "scenarios": [
        {"id": "move", "status": "FAIL", "reasoning": "no movement"},
        {"id": "child", "status": "PASS", "reasoning": "local behavior"}]}
    result = aggregate(plan, verdict, [{"id": "C1"}])
    assert result[0]["scene_status"] == "FAIL"
    assert result[0]["diagnostics"][1]["status"] == "FAIL"
    with pytest.raises(InvalidAttempt):
        aggregate(plan, {"valid": False}, [{"id": "C1"}])


@pytest.mark.parametrize("progress_harness", [None, "independent-progress"])
def test_retry_rebuilds_and_no_result_for_invalid_attempt(tmp_path, monkeypatch, progress_harness):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "original"
    source.mkdir()
    (source / "index.html").write_text("original")
    calls = []

    async def model(work, prompt, name, *args):
        assert args[0] == ((progress_harness or "mock") if name in {"build", "review"} else "mock")
        assert work.is_absolute()
        assert (work / "source/index.html").read_text() == "original"
        calls.append((work.name, name))
        if name == "build":
            return candidate()
        if name == "review":
            return {"approved": not work.name.startswith("attempt-1"), "issues": ["bad setup"]}
        return {"valid": True, "scenarios": [{"id": "move", "status": "PASS", "reasoning": "runtime"}]}

    async def run(*args):
        return []
    monkeypatch.setattr("app.services.scene_harness.execute_plan", run)
    results, proof = asyncio.run(evaluate_scenes(
        source=source, entry="index.html", criteria=[{"id": "C1"}], prompt="move",
        destination=Path("attempts"), harness_id="mock", model_call=model,
        progress_harness=progress_harness))
    assert results[0]["passed"] and proof["attempt"] == 2
    first = next((tmp_path / "attempts").glob("attempt-1-*"))
    assert (first / "invalid.json").is_file() and not (first / "result.json").exists()
    request = json.loads((tmp_path / "attempts" / proof["directory"] / "request.json").read_text())
    assert "bad setup" in request["repair_feedback"][0]["error"]
    assert request["progress_harness"] == proof["progress_harness"] == (progress_harness or "mock")
    assert request["judge_harness"] == proof["judge_harness"] == "mock"
    assert (source / "index.html").read_text() == "original"
    assert [name for _, name in calls] == ["build", "review", "build", "review", "judgment"]


def test_exhausted_retries_never_publish(tmp_path):
    source = tmp_path / "original"
    source.mkdir()
    (source / "index.html").write_text("original")
    async def bad(*args):
        return {"bad": "schema"}
    with pytest.raises(InvalidAttempt, match="no result updated"):
        asyncio.run(evaluate_scenes(source=source, entry="index.html", criteria=[{"id": "C1"}],
                                   prompt="", destination=tmp_path / "attempts", harness_id="mock",
                                   model_call=bad, max_attempts=2))
    assert len(list((tmp_path / "attempts").glob("*/invalid.json"))) == 2
    assert not list((tmp_path / "attempts").glob("*/result.json"))


def test_cross_process_claim_is_exclusive_and_released(tmp_path, monkeypatch):
    from app.config import settings
    from app.services.scene_evaluation import _claim
    monkeypatch.setattr(settings, "sandbox_dir", tmp_path)
    first = _claim("task")
    assert first is not None
    assert _claim("task") is None
    first.close()
    second = _claim("task")
    assert second is not None
    second.close()


def test_real_browser_closure_bridge_input_evidence_and_video(tmp_path):
    from app.services.scene_harness import execute_plan
    game = tmp_path / "game"
    game.mkdir()
    (game / "index.html").write_text(
        "<html><body><h1>Counter</h1><script>(()=>{let value=0;"
        "addEventListener('keydown',e=>{if(e.code==='ArrowRight')value++;});"
        "/*bridge*/})();</script></body></html>", encoding="utf-8")
    raw = candidate()
    raw["insertions"] = [{"path": "index.html", "before": "/*bridge*/",
                          "code": "window.__evalHarness={prepare:()=>{value=5},read:()=>({value})};",
                          "rationale": "Expose closure without modifying input behavior"}]
    raw["scenarios"][0].update(boot_js="!!window.__evalHarness",
                               prepare_js="window.__evalHarness.prepare()",
                               ready_js="window.__evalHarness.read().value===5",
                               observe_js="window.__evalHarness.read()")
    plan = Plan.model_validate(raw)
    apply_insertions(game, plan)
    output = tmp_path / "evidence"
    output.mkdir()
    records = asyncio.run(execute_plan(game, "index.html", plan, output))
    assert [e["state"]["value"] for e in records[0]["events"]] == [0, 5, 6]
    assert len(list((output / "screenshots").glob("*.png"))) == 3
    assert (output / records[0]["video"]).stat().st_size > 0
