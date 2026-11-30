import asyncio
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock
from types import SimpleNamespace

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


def test_source_bundle_relative_root_matches_absolute_root(tmp_path, monkeypatch):
    from app.services.scene_harness import source_bundle, source_inventory
    root = tmp_path / "source"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text('<script src="assets/game.js"></script>')
    (root / "assets/game.js").write_text("window.loaded = true")
    (root / "alternate.html").write_text("unused alternate entry")
    expected = source_bundle(root, "index.html")
    monkeypatch.chdir(tmp_path)
    actual = source_bundle(Path("source"), "index.html")
    assert actual == expected
    assert set(actual[0]) == {"index.html", "assets/game.js"}
    assert source_inventory(Path("source"), *actual) == source_inventory(root, *expected)


def test_original_source_reference_accepts_relative_work_root(tmp_path, monkeypatch):
    import hashlib
    from app.services.atomic_scene import _runtime_refs
    work = tmp_path / "work"
    (work / "source").mkdir(parents=True)
    text = "<script>window.loaded = true;</script>"
    (work / "source/index.html").write_text(text)
    (work / "request.json").write_text(json.dumps({"entry": "index.html"}))
    ref = {"kind": "source", "path": "index.html",
           "sha256": hashlib.sha256(text.encode()).hexdigest(), "quote": text}
    monkeypatch.chdir(tmp_path)
    assert _runtime_refs([ref], {}, Path("work")) == [
        (ref, {"stage": "source", "source_quote": text})]


@pytest.mark.parametrize("relative", [False, True])
@pytest.mark.parametrize("entry", ["../outside/index.html", "absolute", "linked.html", "linked-directory/index.html"])
def test_source_bundle_rejects_entries_outside_source_or_through_symlinks(tmp_path, monkeypatch, relative, entry):
    from app.services.scene_harness import source_bundle
    root = tmp_path / "source"
    root.mkdir()
    (root / "index.html").write_text("ordinary entry")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "index.html").write_text("outside source")
    (root / "linked.html").symlink_to(outside / "index.html")
    (root / "linked-directory").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    if relative:
        root = Path("source")
    if entry == "absolute":
        entry = str(outside / "index.html")
    with pytest.raises(InvalidAttempt, match="game entry must be inside the source copy"):
        source_bundle(root, entry)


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
    assert set(sources) == {"index.html", "child.html", "grandchild.html", "game.js", "dynamic.html", "three.module.js"}
    assert omitted == {"alternate.html": "unreferenced_alternate_html",
                       "build.mjs": "node_build_tool"}
    assert digest_files(tmp_path) == original
    (tmp_path / "game.js").write_text('location.href="alternate.html"', encoding="utf-8")
    with pytest.raises(InvalidAttempt, match="budget"):
        source_bundle(tmp_path, "index.html")


def test_embedded_asset_projection_preserves_code_and_hash_but_not_payload(tmp_path):
    import base64
    import hashlib
    from app.services.scene_harness import project_embedded_base64, source_bundle
    payload = base64.b64encode(b"model-bytes" * 1000).decode()
    text = 'const before = 1; const model = "data:application/octet-stream;base64,' + payload + '"; const after = 2;'
    (tmp_path / "index.html").write_text(text)
    sources, _ = source_bundle(tmp_path, "index.html")
    assert sources["index.html"] == text
    projected, records = project_embedded_base64(sources)
    assert payload not in projected["index.html"]
    assert 'const before = 1;' in projected["index.html"] and 'const after = 2;' in projected["index.html"]
    assert records == [{"path": "index.html", "sha256": hashlib.sha256(b"model-bytes" * 1000).hexdigest(),
                        "decoded_bytes": len(b"model-bytes" * 1000), "encoded_characters": len(payload),
                        "marker": records[0]["marker"]}]


def test_gltf_json_payload_is_projected_without_dropping_its_executable_file():
    import base64
    from app.services.scene_harness import project_embedded_base64
    payload = base64.b64encode(b"glTF" + b"model" * 1000).decode()
    text = 'var ARENA_MODEL_DATA = {"player":"' + payload + '"};'
    projected, records = project_embedded_base64({"assets/arena-assets.js": text})
    assert payload not in projected["assets/arena-assets.js"]
    assert 'var ARENA_MODEL_DATA = {"player":"' in projected["assets/arena-assets.js"]
    assert len(records) == 1 and records[0]["decoded_bytes"] == 5004


def test_composite_engine_projection_requires_the_verified_prefix(monkeypatch):
    import hashlib
    import app.services.scene_harness as harness
    engine = "/* license */\nconsole.log('engine');\n"
    text = ("/* three.js r147 (MIT) */\n" + engine + "\n"
            + "/* THREE.GLTFLoader r147 (MIT) */\nconsole.log('loader');")
    monkeypatch.setattr(harness, "_THREE_R147_SHA256", hashlib.sha256(engine.encode()).hexdigest())
    projected, records = harness.project_verified_three_r147({"assets.js": text})
    assert "console.log('engine')" not in projected["assets.js"]
    assert "console.log('loader')" in projected["assets.js"]
    assert len(records) == 1
    changed = text.replace("console.log('engine')", "console.log('changed')")
    modified, records = harness.project_verified_three_r147({"assets.js": changed})
    assert modified["assets.js"] == changed and not records


def test_judgment_batches_keep_all_images_and_scenarios():
    runtime = [{"id": str(i), "events": [{"screenshot": f"{i}-{j}.png"} for j in range(n)]}
               for i, n in enumerate([48, 30, 0, 33])]
    batches = judgment_batches(runtime)
    assert batches == [["0"], ["1", "2"], ["3"]]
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
    with pytest.raises(InvalidAttempt, match='one scenario exceeds'):
        judgment_batches([{'id': 'too-many', 'events': [{'screenshot': f'{i}.png'} for i in range(49)]}])


def test_source_inventory_hashes_omitted_files_without_trusting_library_names(tmp_path):
    from app.services.scene_harness import source_bundle, source_inventory
    import hashlib
    original = Path(__file__).resolve().parents[1] / 'authoring_module/arena_authoring/vendor/three/build/three.core.min.js'
    (tmp_path / 'index.html').write_text('<html>game</html>')
    (tmp_path / 'three.module.js').write_text('window.score = 999; // a filename does not make this an engine')
    (tmp_path / 'three.core.min.js').write_bytes(original.read_bytes())
    (tmp_path / 'picture.png').write_bytes(b'fixture image')
    sources, omitted = source_bundle(tmp_path, 'index.html')
    inventory = source_inventory(tmp_path, sources, omitted)['files']
    assert set(inventory) == {'index.html', 'three.module.js', 'three.core.min.js', 'picture.png'}
    assert inventory['three.module.js']['source_text_supplied'] is True
    assert inventory['three.module.js']['byte_identical_repository_reference'] is None
    assert inventory['three.core.min.js']['byte_identical_repository_reference'].endswith('/three.core.min.js')
    assert inventory['picture.png']['sha256'] == hashlib.sha256(b'fixture image').hexdigest()


@pytest.mark.parametrize('name', ['three.min.js', 'three.js', 'three.module.min.js'])
def test_source_bundle_supplies_unverified_engine_names_and_modified_library_bodies(tmp_path, name):
    from app.services.scene_harness import source_bundle
    original = Path(__file__).resolve().parents[1] / 'authoring_module/arena_authoring/vendor/three/build/three.module.min.js'
    (tmp_path / 'index.html').write_text(f'<script src="{name}"></script>')
    modified = original.read_text() + '\nwindow.score = 999;\n'
    (tmp_path / name).write_text(modified)
    sources, omitted = source_bundle(tmp_path, 'index.html')
    assert sources[name] == modified
    assert name not in omitted


def test_source_bundle_only_omits_byte_verified_engine_content_regardless_of_name(tmp_path):
    from app.services.scene_harness import source_bundle, source_inventory
    original = Path(__file__).resolve().parents[1] / 'authoring_module/arena_authoring/vendor/three/build/three.module.min.js'
    (tmp_path / 'index.html').write_text('<script src="renamed.js"></script>')
    (tmp_path / 'renamed.js').write_bytes(original.read_bytes())
    sources, omitted = source_bundle(tmp_path, 'index.html')
    assert omitted == {'renamed.js': 'engine_library'}
    assert 'renamed.js' not in sources
    record = source_inventory(tmp_path, sources, omitted)['files']['renamed.js']
    assert record['byte_identical_repository_reference'].endswith('/three.module.min.js')


def test_rubric_sol_model_selection_does_not_mutate_archive_presets(tmp_path, monkeypatch):
    from app.config import HARNESS_PRESETS
    from app.services.scene_harness import invoke_json
    before = copy.deepcopy(HARNESS_PRESETS)
    (tmp_path / 'request.json').write_text('{}')
    (tmp_path / 'schema.json').write_text('{}')

    async def launch(*args, **kwargs):
        assert args[args.index('-m') + 1] == 'gpt-6.1-sol'
        output = Path(args[args.index('--output-last-message') + 1])
        class Process:
            pid = 1234
            returncode = 0
            async def communicate(self, prompt):
                output.write_text('{"ok":true}')
                return b'', b''
        return Process()

    monkeypatch.setattr('app.services.scene_harness.asyncio.create_subprocess_exec', launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr('app.services.scene_harness.shutil.which', lambda _: 'codex')
    assert asyncio.run(invoke_json(tmp_path, 'Read data.', 'direct-authoring',
                                  'codex+gpt-6.1-sol', 60, data_only=True)) == {'ok': True}
    assert HARNESS_PRESETS == before
    assert json.loads((tmp_path / 'direct-authoring-process.json').read_text())['model'] == 'gpt-6.1-sol'


def test_large_judgment_supplies_every_image_once(tmp_path, monkeypatch):
    from app.services.scene_harness import invoke_json, JUDGE_PROMPT
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))
    (tmp_path / "screenshots").mkdir()
    runtime = []
    for name, size in [("first", 48), ("second", 48), ("third", 17)]:
        events = []
        for index in range(size):
            filename = f"screenshots/{name}-{index}.png"
            (tmp_path / filename).write_bytes(f"distinct image {name}-{index}".encode())
            events.append({"screenshot": filename})
        runtime.append({"id": name, "events": events})
    (tmp_path / "runtime.json").write_text(json.dumps(runtime))
    received = []

    async def launch(*args, **kwargs):
        output = Path(args[args.index("--output-last-message") + 1])
        images = [args[i + 1] for i, arg in enumerate(args) if arg == "--image"]
        assert len(images) <= 48
        received.extend(images)
        class Process:
            pid = 1234
            returncode = 0
            async def communicate(self, prompt):
                # The JSON material is the final prompt component.
                material = json.loads('{"request.json":' + prompt.decode().split('{"request.json":', 1)[1])
                assert len(material["screenshot_files"]) == len(images)
                assert "ignore ms" in material["driver_contract"]["ms"]
                assert "NOT exact DOM-event" in material["driver_contract"]["timing"]
                assert "NOT a rubric tolerance" in material["driver_contract"]["timing"]
                assert "uncaught page JavaScript" in material["driver_contract"]["errors"]
                assert "page.reload" in material["driver_contract"]["reload"]
                assert "never repeats prepare_js" in material["driver_contract"]["reload"]
                assert "950000" in material["driver_contract"]["input_budget"]
                output.write_text(json.dumps({"valid": True, "scenarios": [
                    {"id": sid, "status": "PASS", "reasoning": "actual evidence"}
                    for sid in material["judgment_scope"]]}))
                return b"", b""
        return Process()

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    verdict = asyncio.run(invoke_json(tmp_path, JUDGE_PROMPT, "judgment", "codex+gpt-5.6-sol", 60))
    assert [row["id"] for row in verdict["scenarios"]] == ["first", "second", "third"]
    assert len(received) == len(set(received)) == 113
    manifest = json.loads((tmp_path / "judgment-request.json").read_text())
    assert len(json.loads(manifest["prompt"])) == 3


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


def test_sampling_schema_explains_disabled_and_minimum_enabled_interval():
    field = Plan.model_json_schema()["$defs"]["Scenario"]["properties"]["sample_interval_ms"]
    assert "0 disables sampling" in field["description"]
    assert "50..1000 ms" in field["description"]
    raw = candidate()
    raw["scenarios"][0]["sample_interval_ms"] = 1
    with pytest.raises(ValueError, match="0 or at least 50"):
        Plan.model_validate(raw)
    for interval in (0, 50, 1000):
        raw["scenarios"][0]["sample_interval_ms"] = interval
        assert Plan.model_validate(raw).scenarios[0].sample_interval_ms == interval


def test_long_native_hold_preserves_one_input_and_does_not_enable_dormant_samples(tmp_path):
    from app.services.scene_harness import execute_plan, validate_captured_runtime
    game, work = tmp_path / "game", tmp_path / "evidence"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text(
        '<html><body>Hold fixture<script>window.__arena_state={downs:0,ups:0,elapsed:0};'
        'let start;addEventListener("keydown",e=>{if(e.code==="KeyW"){'
        'window.__arena_state.downs++;start=performance.now()}});'
        'addEventListener("keyup",e=>{if(e.code==="KeyW"){'
        'window.__arena_state.ups++;window.__arena_state.elapsed=performance.now()-start}})'
        '</script></body></html>')
    raw = candidate()
    raw["scenarios"][0].update(
        sample_interval_ms=0,
        sample_observe_js='(()=>{throw Error("disabled sampler must not execute")})()',
        actions=[{"kind": "hold", "key": "w", "ms": 12000}])
    plan = Plan.model_validate(raw)
    runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
    row = runtime[0]
    state = row["events"][-1]["state"]
    assert state["downs"] == state["ups"] == 1
    assert state["elapsed"] >= 11500
    assert not row.get("samples") and not row["errors"]
    assert [edge["kind"] for edge in row["actions"][0]["input_edges"]] == ["key_down", "key_up"]
    validate_captured_runtime(plan, runtime, work)


def test_navigation_binding_deadline_is_positive_finite_and_navigation_only():
    from app.services.scene_harness import AtomicCheck
    default = AtomicCheck(atom_id="a", case_id="default")
    assert default.trigger_phase == "action" and default.navigation_deadline_ms is None
    valid = AtomicCheck(atom_id="a", case_id="default", trigger_phase="navigation", navigation_deadline_ms=3000)
    assert valid.navigation_deadline_ms == 3000
    with pytest.raises(ValueError, match="requires trigger_phase=navigation"):
        AtomicCheck(atom_id="a", case_id="default", navigation_deadline_ms=3000)
    for deadline in (0, -1, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            AtomicCheck(atom_id="a", case_id="default", trigger_phase="navigation", navigation_deadline_ms=deadline)


def test_driver_records_actual_hold_dispatch_bounds_and_releases_after_failure():
    from app.services.scene_harness import Action, perform_action
    calls = []

    async def down(key):
        calls.append(("down", key))

    async def up(key):
        calls.append(("up", key))

    async def wait(ms):
        calls.append(("wait", ms))

    page = SimpleNamespace(keyboard=SimpleNamespace(down=down, up=up), wait_for_timeout=wait)

    class Timing:
        now = 0

        async def run(self, operation, invoke, expected_ms=0):
            start = self.now
            result = await invoke()
            self.now += expected_ms + {"key_down": 2, "key_up": 3}.get(operation, 0)
            return result, {"host_start": {"monotonic_ms": start}, "host_end": {"monotonic_ms": self.now}}

    record = {"input_edges": []}
    asyncio.run(perform_action(page, Action(kind="hold", key="ArrowRight", ms=1000), timing=Timing(), record=record))
    assert calls == [("down", "ArrowRight"), ("wait", 1000), ("up", "ArrowRight")]
    assert record["hold_duration_ms_bounds"] == [1000, 1005]
    assert [edge["kind"] for edge in record["input_edges"]] == ["key_down", "key_up"]

    async def failed_wait(ms):
        raise InvalidAttempt("simulated host interruption")

    calls.clear()
    with pytest.raises(InvalidAttempt, match="host interruption"):
        asyncio.run(perform_action(page, Action(kind="hold", key="ArrowRight"),
                                   timing=Timing(), record={"input_edges": []}, waiter=failed_wait))
    assert calls == [("down", "ArrowRight"), ("up", "ArrowRight")]


def test_blur_requires_a_key_to_release_outside_the_game():
    from app.services.scene_harness import Action
    assert Action(kind="blur", key="Space").key == "Space"
    with pytest.raises(ValueError, match="keyboard action needs key"):
        Action(kind="blur")


def make_blur_pages(lose_focus=True):
    calls, closed = [], []
    focused = {"game": True, "blank": False}
    context = SimpleNamespace()

    def front(name):
        async def invoke():
            for key in focused:
                focused[key] = False
            if name == "game" or lose_focus:
                focused[name] = True
            calls.append(("front", name))
        return invoke

    def observe(name):
        async def invoke(expression):
            calls.append(("observe", name))
            return {"has_focus": focused[name],
                    "visibility": "visible" if focused[name] else "hidden"}
        return invoke

    def wait(name):
        async def invoke(expression, **kwargs):
            calls.append(("wait_focus", name))
            if not lose_focus:
                raise TimeoutError("simulated focus timeout")
        return invoke

    async def new_cdp_session(target):
        name = "blank" if target is getattr(context, "blank", None) else "game"

        async def send(method, params):
            assert method == "Emulation.setFocusEmulationEnabled"
            calls.append(("focus_emulation", name, params["enabled"]))

        async def detach():
            calls.append(("detach", name))

        return SimpleNamespace(send=send, detach=detach)

    context.new_cdp_session = new_cdp_session

    async def game_up(key):
        calls.append(("up", "game", key))

    async def blank_up(key):
        calls.append(("up", "blank", key))

    async def close():
        closed.append(True)
        calls.append(("close", "blank"))

    async def new_page():
        context.blank = SimpleNamespace(keyboard=SimpleNamespace(up=blank_up),
                                       bring_to_front=front("blank"),
                                       evaluate=observe("blank"),
                                       wait_for_function=wait("blank"), close=close)
        calls.append(("new_page", "blank"))
        return context.blank

    context.new_page = new_page
    page = SimpleNamespace(context=context, keyboard=SimpleNamespace(up=game_up),
                           bring_to_front=front("game"), evaluate=observe("game"),
                           wait_for_function=wait("game"))
    return page, context, calls, focused, closed


def test_blur_releases_key_on_temporary_page_and_restores_game_focus():
    from app.services.scene_harness import Action, perform_action
    page, context, calls, focused, closed = make_blur_pages()
    record = {"input_edges": []}
    asyncio.run(perform_action(page, Action(kind="blur", key="Space"), record=record))
    assert ("up", "blank", "Space") in calls
    assert ("up", "game", "Space") not in calls
    assert calls.index(("front", "blank")) < calls.index(("up", "blank", "Space")) < calls.index(("front", "game"))
    assert closed == [True] and focused["game"] is True
    assert record["focus_cycle"]["game_focus"] == {"has_focus": False, "visibility": "hidden"}
    assert record["focus_cycle"]["temporary_focus"]["has_focus"] is True
    assert record["focus_cycle"]["returned_focus"]["has_focus"] is True
    assert record["focus_cycle"]["key_released_on"] == "temporary_blank_page"
    assert record["focus_cycle"]["initial_focus"]["has_focus"] is True
    assert record["focus_cycle"]["focus_emulation_enabled"] is False
    assert ("focus_emulation", "game", False) in calls
    assert ("focus_emulation", "blank", False) in calls
    assert not [call for call in calls if call[0] == "focus_emulation" and call[2] is not False]


def test_blur_rejects_missing_focus_transition_and_cleans_up():
    from app.services.scene_harness import Action, perform_action
    page, context, calls, focused, closed = make_blur_pages(lose_focus=False)
    with pytest.raises(InvalidAttempt, match="focus"):
        asyncio.run(perform_action(page, Action(kind="blur", key="Shift"), record={"input_edges": []}))
    assert not [call for call in calls if call[0] == "up"]
    assert closed == [True] and focused["game"] is True


@pytest.mark.parametrize("failure", [None, "http", "unchanged_origin", "initialization"])
def test_reload_uses_native_navigation_and_boot_readiness(failure):
    from app.services.scene_harness import Action, PAGE_CLOCK_JS, perform_action
    calls, record = [], {"input_edges": []}

    class Page:
        async def evaluate(self, expression):
            assert expression == PAGE_CLOCK_JS  # No location.reload or preparation JavaScript.
            calls.append("clock")
            return {"time_origin_ms": 1000 if len(calls) == 1 or failure == "unchanged_origin" else 2000,
                    "now_ms": 10}

        async def reload(self, **kwargs):
            assert kwargs == {"wait_until": "load", "timeout": 60000}
            calls.append("reload")
            return SimpleNamespace(ok=failure != "http")

        async def wait_for_function(self, expression, **kwargs):
            assert expression == "window.nativeInitialized" and kwargs == {"timeout": 30000}
            calls.append("boot")
            if failure == "initialization":
                raise TimeoutError("initialization did not complete")

    run = perform_action(Page(), Action(kind="reload"), record=record, boot_js="window.nativeInitialized")
    if failure:
        with pytest.raises(TimeoutError if failure == "initialization" else InvalidAttempt):
            asyncio.run(run)
    else:
        asyncio.run(run)
        assert calls == ["clock", "reload", "boot", "clock"]
        assert record["navigation"]["initialization"]["validated"] is True
        assert record["navigation"]["page_clock_before"]["time_origin_ms"] != record["navigation"]["page_clock_after"]["time_origin_ms"]


def test_prompt_distinguishes_immutable_source_from_approved_additive_game_copy():
    from app.services.scene_harness import BUILD_PROMPT, REVIEW_PROMPT
    assert "950000 characters" in BUILD_PROMPT
    assert "Never trim already captured evidence" in BUILD_PROMPT
    assert "original artifact and source/" in REVIEW_PROMPT
    assert "disposable game/ copy" in REVIEW_PROMPT
    assert "presence alone is not a reason to reject" in REVIEW_PROMPT


@pytest.mark.parametrize("monotonic_end,wall_end", [(7.47 * 3600000, 7.47 * 3600000), (3000, 7.47 * 3600000)])
def test_long_host_pause_or_clock_discontinuity_invalidates_driver_step(monotonic_end, wall_end):
    from app.services.scene_harness import _DriverTiming
    row = {"id": "hold"}
    timing = _DriverTiming(row, 0)
    start = {"monotonic_ms": 0, "wall_time_ms": 100000}
    end = {"monotonic_ms": monotonic_end, "wall_time_ms": 100000 + wall_end}
    timing.last = start
    stamps = iter([start, end])
    timing.stamp = lambda: next(stamps)

    async def native_action():
        return "completed after resume"

    with pytest.raises(InvalidAttempt, match="driver interruption or clock discontinuity"):
        asyncio.run(timing.run("hold", native_action, expected_ms=3000))
    assert row["integrity_error"]["reason"] == "driver_interruption_or_clock_discontinuity"
    assert row["integrity_error"]["limit_ms"] == 33000


def test_operation_timeout_is_not_masked_as_clock_discontinuity():
    from app.services.scene_harness import _DriverTiming
    row = {'id': 'boot'}
    timing = _DriverTiming(row, 0)
    start = {'monotonic_ms': 0, 'wall_time_ms': 100000}
    end = {'monotonic_ms': 30001, 'wall_time_ms': 130001}
    timing.last = start
    stamps = iter([start, end, end])
    timing.stamp = lambda: next(stamps)

    async def expired():
        raise asyncio.TimeoutError('readiness never became true')

    with pytest.raises(InvalidAttempt, match='driver operation timed out during boot readiness'):
        asyncio.run(timing.run('boot readiness', expired))
    assert row['integrity_error']['reason'] == 'driver_operation_timeout'


def test_long_gap_between_steps_rejected_before_next_browser_call():
    from app.services.scene_harness import _DriverTiming
    row = {"id": "scene"}
    timing = _DriverTiming(row, 0)
    timing.last = {"monotonic_ms": 0, "wall_time_ms": 100000}
    timing.stamp = lambda: {"monotonic_ms": 7.47 * 3600000, "wall_time_ms": 100000 + 7.47 * 3600000}

    async def forbidden():
        raise AssertionError("no further browser action after long interruption")

    with pytest.raises(InvalidAttempt, match="between driver steps"):
        asyncio.run(timing.run("screenshot", forbidden))
    # A subsequent key release/cleanup is not blocked forever by the old timestamp.
    assert timing.last == timing.stamp()


def test_driver_preserves_real_timing_without_using_infrastructure_limit_as_rubric_tolerance():
    from app.services.scene_harness import _DriverTiming
    row = {"id": "hold"}
    timing = _DriverTiming(row, 0)
    start = {"monotonic_ms": 0, "wall_time_ms": 100000}
    end = {"monotonic_ms": 3200, "wall_time_ms": 103200}
    timing.last = start
    stamps = iter([start, end])
    timing.stamp = lambda: next(stamps)

    async def native_action():
        return "ok"

    value, interval = asyncio.run(timing.run("hold", native_action, expected_ms=3000))
    assert value == "ok" and interval == {"host_start": start, "host_end": end}
    assert "integrity_error" not in row


def test_cleanup_timeout_does_not_wait_for_cancellation_and_consumes_late_failure():
    from app.services.scene_harness import _bounded_cleanup, _pending_cleanup_tasks

    async def exercise():
        release = asyncio.Event()

        async def uncooperative_close():
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            raise RuntimeError("late close failure")

        with pytest.raises(TimeoutError, match="cleanup did not finish"):
            await _bounded_cleanup(uncooperative_close, timeout=.01)
        pending = list(_pending_cleanup_tasks)
        assert pending and all(not task.done() for task in pending)
        release.set()
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.sleep(0)
        assert not _pending_cleanup_tasks

    asyncio.run(exercise())


@pytest.mark.parametrize("blocked,prior_error", [
    ("context.close", False), ("browser.close", False), ("playwright.stop", False),
    ("video.path", False), ("context.close", True), ("browser.close", True), ("playwright.stop", True),
])
def test_cleanup_persists_evidence_before_close_and_preserves_original_error(tmp_path, monkeypatch, blocked, prior_error):
    from app.services import scene_harness as harness
    work = tmp_path / "evidence"
    work.mkdir()
    game = tmp_path / "game"
    game.mkdir()
    (game / "index.html").write_text("fixture")
    closed, limits = [], []
    bounded = harness._bounded_cleanup

    async def quick_cleanup(invoke, timeout):
        limits.append(timeout)
        return await bounded(invoke, min(timeout, .01))

    async def close(operation):
        # This assertion runs inside close, before it can block or fail.
        saved = json.loads((work / "runtime.json").read_text())
        assert saved[0]["id"] == "move"
        assert saved[0]["error_collection"]["end"] is not None
        assert saved[0]["error_collection"]["completed"] is not prior_error
        closed.append(operation)
        if operation == blocked:
            await asyncio.Event().wait()

    async def video_path():
        await close("video.path")
        return str(work / "videos/test.webm")

    class Page:
        video = SimpleNamespace(path=video_path) if blocked == "video.path" else None

        def __init__(self):
            self.keyboard = SimpleNamespace(press=self.press)

        def on(self, *args):
            pass

        def remove_listener(self, *args):
            pass

        async def press(self, *args):
            pass

        async def goto(self, *args, **kwargs):
            self.url = args[0]
            return SimpleNamespace(ok=True)

        async def wait_for_function(self, *args, **kwargs):
            if prior_error:
                raise InvalidAttempt("original adapter failure")

        async def evaluate(self, expression):
            if expression == harness.PAGE_CLOCK_JS:
                return {"time_origin_ms": 100000, "now_ms": 100}
            return True if expression == "true" else {"value": 1}

        async def screenshot(self, path):
            Path(path).write_bytes(b"image")

    page = Page()

    class Context:
        async def new_page(self):
            return page

        async def close(self):
            await close("context.close")

    class Browser:
        async def new_context(self, **kwargs):
            assert bool(kwargs.get("record_video_dir")) is (blocked == "video.path")
            return Context()

        async def close(self):
            await close("browser.close")

    async def launch(**kwargs):
        return Browser()

    async def stop():
        await close("playwright.stop")

    async def start():
        return SimpleNamespace(chromium=SimpleNamespace(launch=launch), stop=stop)

    monkeypatch.setattr(harness, "_bounded_cleanup", quick_cleanup)
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: SimpleNamespace(start=start))
    if blocked in {"browser.close", "playwright.stop"} and not prior_error:
        result = asyncio.run(harness.execute_plan(game, "index.html", Plan.model_validate(candidate()), work,
                                                 record_video=False))
        assert result[0]["error_collection"]["completed"] is True
    else:
        expected = "original adapter failure" if prior_error else "browser cleanup failed"
        with pytest.raises(InvalidAttempt, match=expected):
            asyncio.run(harness.execute_plan(game, "index.html", Plan.model_validate(candidate()), work,
                                             record_video=blocked == "video.path"))
    runtime = json.loads((work / "runtime.json").read_text())
    assert runtime[0]["cleanup_errors"][0]["operation"] == blocked
    assert "TimeoutError" in runtime[0]["cleanup_errors"][0]["error"]
    assert json.loads((work / "cleanup.json").read_text())["cleanup_errors"] == runtime[0]["cleanup_errors"]
    assert closed[-1] == "playwright.stop"
    assert {"context.close", "browser.close", "playwright.stop"} <= set(closed)
    assert all(limit == 10 for limit in limits)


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
    assert outcome.score is None and outcome.measured_score == .75
    assert (outcome.score_lower, outcome.score_upper) == (.6, .8)
    assert outcome.judged == 2 and outcome.declared == 3
    assert outcome.not_evaluated == ["c"]
    outcome, _ = score_run([{"id": "c"}], rows[2:])
    assert outcome.score is None and outcome.judged == 0


@pytest.mark.parametrize("own_status", ["PASS", "UNDISCOVER"])
def test_missing_prerequisite_excludes_score_without_inventing_legacy_fail(own_status):
    raw = candidate()
    raw["scenarios"].append({**raw["scenarios"][0], "id": "child", "depends_on": ["move"]})
    plan = Plan.model_validate(raw)
    verdict = {"valid": True, "scenarios": [
        {"id": "move", "status": "FAIL", "reasoning": "no movement"},
        {"id": "child", "status": own_status, "reasoning": "local behavior"}]}
    result = aggregate(plan, verdict, [{"id": "C1"}])
    assert result[0]["scene_status"] == "FAIL"
    assert result[0]["diagnostics"][1]["status"] == own_status
    assert result[0]["diagnostics"][1]["score_status"] == "UNDISCOVER"
    assert verdict["scenarios"][1]["status"] == own_status
    with pytest.raises(InvalidAttempt):
        aggregate(plan, {"valid": False}, [{"id": "C1"}])


def test_missing_hint_does_not_override_independent_legacy_judgment():
    raw = candidate()
    raw["scenarios"][0]["missing_reason"] = "Unverified suspected missing behavior"
    result = aggregate(Plan.model_validate(raw), {"valid": True, "scenarios": [
        {"id": "move", "status": "UNDISCOVER", "reasoning": "Native capture did not establish it."}]},
        [{"id": "C1"}])[0]
    assert result["scene_status"] == "UNDISCOVER"


def test_missing_hint_with_actions_still_collects_real_native_evidence(tmp_path):
    from app.services.scene_harness import execute_plan, validate_captured_runtime
    game, work = tmp_path / "game", tmp_path / "evidence"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text(
        '<html><body>Counter<script>window.__arena_state={value:0};'
        'addEventListener("keydown",e=>{if(e.code==="ArrowRight")window.__arena_state.value++})'
        '</script></body></html>')
    raw = candidate()
    raw["scenarios"][0]["missing_reason"] = "A separate rendering feature may be missing."
    plan = Plan.model_validate(raw)
    runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
    assert runtime[0]["missing_reason"] == plan.scenarios[0].missing_reason
    assert [event["state"]["value"] for event in runtime[0]["events"]] == [0, 0, 1]
    assert len(runtime[0]["actions"]) == 1
    assert len(list((work / "screenshots").glob("*.png"))) == 3
    validate_captured_runtime(plan, runtime, work)


def test_missing_hint_without_actions_explicitly_records_no_capture(tmp_path):
    from app.services.scene_harness import execute_plan, validate_captured_runtime
    game, work = tmp_path / "game", tmp_path / "evidence"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text("<html>Empty original document</html>")
    raw = candidate()
    raw["scenarios"][0].update(missing_reason="No implemented movement.", actions=[])
    plan = Plan.model_validate(raw)
    runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
    assert runtime[0]["capture_status"] == "not_executed_missing_feature_hint"
    assert runtime[0]["events"] == runtime[0]["actions"] == []
    assert "navigation" not in runtime[0]
    validate_captured_runtime(plan, runtime, work)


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

    async def run(*args, **kwargs):
        assert kwargs["judge_harness"] == "mock"
        return []
    monkeypatch.setattr("app.services.scene_harness.execute_plan", run)
    results, proof = asyncio.run(evaluate_scenes(
        source=source, entry="index.html", criteria=[{"id": "C1"}], prompt="move",
        destination=Path("attempts"), harness_id="mock", model_call=model,
        progress_harness=progress_harness))
    assert results[0]["passed"] and proof["attempt"] == 2
    assert proof["independent_judgments"] == proof["judgment_attempts"] == 2
    assert proof["repeatability_verified"] is True and proof["formal_ranking"] is False
    first = next((tmp_path / "attempts").glob("attempt-1-*"))
    assert (first / "invalid.json").is_file() and not (first / "result.json").exists()
    request = json.loads((tmp_path / "attempts" / proof["directory"] / "request.json").read_text())
    assert "bad setup" in request["repair_feedback"][0]["error"]
    assert request["previous_candidate"] == candidate()
    assert request["progress_harness"] == proof["progress_harness"] == (progress_harness or "mock")
    assert request["judge_harness"] == proof["judge_harness"] == "mock"
    assert (source / "index.html").read_text() == "original"
    assert [name for _, name in calls] == ["build", "review", "build", "review", "judgment", "judgment"]


@pytest.mark.parametrize("filename", ["plan.json", "build.json"])
def test_retry_after_restart_uses_latest_failed_candidate(tmp_path, filename):
    source, destination = tmp_path / "source", tmp_path / "attempts"
    source.mkdir()
    (source / "index.html").write_text("original")
    previous = destination / "attempt-3-old"
    previous.mkdir(parents=True)
    (previous / "invalid.json").write_text(json.dumps({"error": "repair final action"}))
    old = candidate()
    old["summary"] = "preserve this prior design"
    (previous / filename).write_text(json.dumps(old))
    if filename == "build.json":
        (previous / "plan.json").write_text("broken JSON")

    async def build(work, prompt, name, *args):
        request = json.loads((work / "request.json").read_text())
        assert name == "build" and "previous_candidate" in prompt
        assert request["previous_candidate"] == old
        assert request["repair_feedback"] == [{"attempt": previous.name, "error": "repair final action"}]
        return {}  # Stop before any execution.

    with pytest.raises(InvalidAttempt, match="no result updated"):
        asyncio.run(evaluate_scenes(source=source, entry="index.html", criteria=[{"id": "C1"}],
                                   prompt="move", destination=destination, harness_id="mock",
                                   model_call=build, max_attempts=1))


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
        "addEventListener('keydown',e=>{if(e.code==='ArrowRight'){value++;throw new Error('native counter error');}});"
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
    row = records[0]
    assert row["navigation"]["host_before"]["monotonic_ms"] <= row["navigation"]["host_after"]["monotonic_ms"]
    time_origin = row["navigation"]["page_clock"]["time_origin_ms"]
    for event in row["events"]:
        capture = event["capture"]
        assert capture["observation"]["host_end"]["monotonic_ms"] <= capture["screenshot"]["host_start"]["monotonic_ms"]
        screenshot = capture["screenshot"]
        assert screenshot["host_start"]["monotonic_ms"] <= screenshot["host_end"]["monotonic_ms"]
        assert screenshot["page_clock_before"]["time_origin_ms"] == screenshot["page_clock_after"]["time_origin_ms"] == time_origin
        assert screenshot["page_clock_before"]["now_ms"] <= screenshot["page_clock_after"]["now_ms"]
    collection = row["error_collection"]
    assert collection["completed"] and collection["source"] == "playwright.pageerror"
    assert "uncaught page JavaScript" in collection["scope"]
    assert len(row["errors"]) == len(row["error_events"]) == 1
    error = row["error_events"][0]
    assert error["index"] == 0 and error["message"] == row["errors"][0]
    assert "native counter error" in error["message"] and "index.html" in error["stack"]
    assert collection["start"]["monotonic_ms"] <= error["host_received"]["monotonic_ms"] <= collection["end"]["monotonic_ms"]
    assert row["events"][-1]["action_index"] == row["actions"][0]["action_index"] == 0
    assert row["actions"][0]["input_edges"][0]["kind"] == "press"


def test_real_browser_reload_reinitializes_and_keeps_additive_bridge(tmp_path):
    from app.services.scene_harness import execute_plan, validate_captured_runtime
    game, work = tmp_path / "game", tmp_path / "evidence"
    game.mkdir()
    work.mkdir()
    original = (
        "<html><body><h1>Reload fixture</h1><script>(()=>{"
        "let value=0,prepared=0,initialized=false;"
        "const loads=Number(sessionStorage.loads||0)+1;sessionStorage.loads=String(loads);"
        "addEventListener('keydown',e=>{if(e.code==='ArrowRight')value++});"
        "setTimeout(()=>{throw new Error('native startup '+loads)},10);"
        "setTimeout(()=>{initialized=true},40);"
        "/*bridge*/})();</script></body></html>"
    ).encode()
    (game / "index.html").write_bytes(original)
    raw = candidate()
    raw["insertions"] = [{"path": "index.html", "before": "/*bridge*/",
                          "code": "window.__evalHarness={prepare:()=>{value=5;prepared++},read:()=>({value,prepared,initialized,loads})};",
                          "rationale": "Expose native closure state through an inert additive bridge"}]
    raw["scenarios"][0].update(
        boot_js="!!window.__evalHarness && window.__evalHarness.read().initialized",
        prepare_js="window.__evalHarness.prepare()",
        ready_js="window.__evalHarness.read().value===5",
        observe_js="window.__evalHarness.read()",
        actions=[{"kind": "press", "key": "ArrowRight"}, {"kind": "reload"},
                 {"kind": "press", "key": "ArrowRight"}, {"kind": "reload"}])
    plan = Plan.model_validate(raw)
    apply_insertions(game, plan)
    patched = (game / "index.html").read_bytes()
    records = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
    row = records[0]
    # Native state is reset on each document load, and preparation is not repeated.
    assert [e["state"]["value"] for e in row["events"]] == [0, 5, 6, 0, 1, 0]
    assert [e["state"]["prepared"] for e in row["events"]] == [0, 1, 1, 0, 0, 0]
    assert [e["state"]["loads"] for e in row["events"]] == [1, 1, 1, 2, 2, 3]
    assert all(e["state"]["initialized"] for e in row["events"])
    assert len(row["errors"]) == len(row["error_events"]) == 3
    assert all(f"native startup {i}" in error for i, error in enumerate(row["errors"], 1))
    assert row["error_collection"]["completed"] is True
    previous_origin = row["navigation"]["page_clock"]["time_origin_ms"]
    for index in (1, 3):
        action = row["actions"][index]
        navigation = action["navigation"]
        before, after = navigation["page_clock_before"], navigation["page_clock_after"]
        assert before["time_origin_ms"] == previous_origin != after["time_origin_ms"]
        previous_origin = after["time_origin_ms"]
        assert action["input_edges"][0]["kind"] == "reload"
        assert navigation["host_after"]["monotonic_ms"] <= navigation["initialization"]["host_start"]["monotonic_ms"]
        assert navigation["initialization"]["host_end"]["monotonic_ms"] <= row["events"][index + 2]["capture"]["observation"]["host_start"]["monotonic_ms"]
    assert len(list((work / "screenshots").glob("*.png"))) == 6
    assert (game / "index.html").read_bytes() == patched
    assert patched.replace(raw["insertions"][0]["code"].encode() + b"\n", b"") == original
    validate_captured_runtime(plan, records, work)
    # Recovery must not accept an uncompleted reload or a screenshot from its old document.
    for defect in ("same_origin", "not_initialized", "old_screenshot"):
        broken = copy.deepcopy(records)
        navigation = broken[0]["actions"][1]["navigation"]
        if defect == "same_origin":
            navigation["page_clock_after"] = navigation["page_clock_before"]
        elif defect == "not_initialized":
            navigation["initialization"]["validated"] = False
        else:
            broken[0]["events"][3]["capture"]["screenshot"]["page_clock_after"] = navigation["page_clock_before"]
        with pytest.raises(InvalidAttempt, match="reload"):
            validate_captured_runtime(plan, broken, work)


def test_source_bundle_deduplicates_byte_identical_js_copies(tmp_path):
    from app.services.scene_harness import source_bundle
    (tmp_path / "assets").mkdir()
    (tmp_path / "dist").mkdir()
    (tmp_path / "index.html").write_text('<script src="assets/a.js"></script>')
    (tmp_path / "assets/a.js").write_text("const game = 1;")
    (tmp_path / "dist/a.js").write_text("const game = 1;")
    (tmp_path / "dist/other.js").write_text("const other = 2;")
    sources, omitted = source_bundle(tmp_path, "index.html")
    assert set(sources) == {"index.html", "assets/a.js", "dist/other.js"}
    assert omitted == {"dist/a.js": "duplicate_content_of:assets/a.js"}


# --- the native prefix (Scenario.prepare_after_actions; evaluation policy native_prefix) -----

def prefixed(**changes):
    scene = {"id": "rally", "criterion_id": "C1", "goal": "native start, then the injected precondition",
             "tests": "the rally continues natively", "forbidden": ["assign the tested result"],
             "source_evidence": ["index.html:1"], "prepare_js": "window.__prepare()",
             "ready_js": "window.score === 10", "prepare_after_actions": 1,
             "actions": [{"kind": "press", "key": "Enter"}, {"kind": "wait", "ms": 100}]}
    scene.update(changes)
    return {"summary": "native prefix", "scenarios": [scene]}


@pytest.mark.parametrize("changes, message", [
    ({"prepare_after_actions": 3}, "exceeds the scene's 2 actions"),
    ({"prepare_js": "null"}, "requires a real preparation"),
    ({"prepare_js": " void 0 "}, "requires a real preparation"),
    ({"prepare_js": "undefined"}, "requires a real preparation"),
    ({"acquisition_mode": "source"}, "source and adaptive acquisition have no native prefix"),
    ({"acquisition_mode": "adaptive", "actions": [], "adaptive_policy": {"harness_id": "codex+gpt-6.1-terra"}},
     "source and adaptive acquisition have no native prefix"),
    ({"actions": [{"kind": "reload"}, {"kind": "wait", "ms": 100}]}, "action 0 is reload"),
    ({"actions": [{"kind": "blur", "key": "a"}, {"kind": "wait", "ms": 100}]}, "action 0 is blur"),
    # Released only after the prefix, so held across preparation.
    ({"actions": [{"kind": "key_down", "key": "Enter"}, {"kind": "key_up", "key": "Enter"}]}, "leaves key Enter held"),
    ({"prepare_after_actions": 2, "actions": [{"kind": "key_down", "key": "Shift+K"}, {"kind": "key_up", "key": "K"}]},
     "leaves key Shift held"),
    ({"actions": [{"kind": "mouse_down", "button": "right"}, {"kind": "mouse_up", "button": "right"}]},
     "leaves right mouse button held"),
    ({"prepare_after_actions": 2, "actions": [{"kind": "mouse_down"}, {"kind": "mouse_up", "button": "right"}]},
     "leaves left mouse button held"),
    ({"prepare_after_actions": -1}, "greater than or equal to 0"),
    ({"prepare_after_actions": "1"}, "valid integer"),
    ({"prepare_after_actions": True}, "valid integer"),
    ({"prepare_after_actions": 1.0}, "valid integer"),
])
def test_a_native_prefix_defect_is_refused_when_the_plan_is_read(changes, message):
    with pytest.raises(ValueError, match=message):
        Plan.model_validate(prefixed(**changes))


def test_a_native_prefix_holds_released_native_input_and_appears_only_where_used():
    from app.services.scene_harness import plan_schema_for_request
    actions = [{"kind": "key_down", "key": "Shift+K"}, {"kind": "key_up", "key": "Shift+K"},
               {"kind": "mouse_down", "x": 10, "y": 10}, {"kind": "move", "x": 20, "y": 20},
               {"kind": "mouse_up", "x": 20, "y": 20}, {"kind": "hold", "key": "3+Enter", "ms": 50},
               {"kind": "press", "key": "J"}, {"kind": "click"}, {"kind": "wheel", "dy": 5},
               {"kind": "wait", "ms": 500, "until_js": "window.started === true"}]
    plan = Plan.model_validate(prefixed(prepare_after_actions=len(actions), actions=actions))
    dump = plan.model_dump()
    assert dump["scenarios"][0]["prepare_after_actions"] == len(actions)
    assert Plan.model_validate(dump).model_dump() == dump
    # Without a prefix the scene serializes exactly as before the field existed.
    plain = Plan.model_validate(prefixed(prepare_after_actions=0))
    assert "prepare_after_actions" not in plain.model_dump()["scenarios"][0]
    assert "prepare_after_actions" not in plain.model_dump(mode="json")["scenarios"][0]
    assert "prepare_after_actions" not in json.dumps(Plan.model_json_schema())
    # Only a run whose frozen policy enables the prefix sees the field in its schema.
    request = {"progress_harness": "codex+gpt-6.1-terra"}
    assert "prepare_after_actions" not in json.dumps(plan_schema_for_request(request))
    off = {**request, "evaluation_policy": {"settings": {"native_prefix": False}}}
    assert plan_schema_for_request(off) == plan_schema_for_request(request)
    on = plan_schema_for_request({**request, "evaluation_policy": {"settings": {"native_prefix": True}}})
    properties = on["$defs"]["Scenario"]["properties"]
    assert list(properties)[list(properties).index("prepare_js") + 1] == "prepare_after_actions"
    assert properties["prepare_after_actions"]["minimum"] == 0
    del properties["prepare_after_actions"]
    assert on == plan_schema_for_request(request)


def test_only_a_policy_with_native_prefix_admits_a_prefixed_plan(tmp_path):
    from app.services.scene_harness import execute_plan, validate_plan_native_prefix
    plan = Plan.model_validate(prefixed())
    validate_plan_native_prefix(plan, True)
    for enabled in (False, None):
        with pytest.raises(InvalidAttempt, match="rally: prepare_after_actions is unavailable"):
            validate_plan_native_prefix(plan, enabled)
    validate_plan_native_prefix(Plan.model_validate(prefixed(prepare_after_actions=0)), False)
    # The executor refuses it as well, before any browser starts.
    (tmp_path / "game").mkdir()
    with pytest.raises(InvalidAttempt, match="does not enable native_prefix"):
        asyncio.run(execute_plan(tmp_path / "game", "index.html", plan, tmp_path, record_video=False))
    assert not (tmp_path / "screenshots").exists()


def test_a_run_without_a_policy_repairs_a_prefixed_plan_instead_of_running_it(tmp_path, monkeypatch):
    source = tmp_path / "original"
    source.mkdir()
    (source / "index.html").write_text("original")
    builds, executed = [], []

    async def model(work, prompt, name, *args):
        if name == "build":
            builds.append(json.loads((work / "request.json").read_text()))
            assert "prepare_after_actions" not in (work / "schema.json").read_text()
            return prefixed() if len(builds) == 1 else prefixed(prepare_after_actions=0)
        if name == "review":
            return {"approved": True, "issues": []}
        return {"valid": True, "scenarios": [{"id": "rally", "status": "PASS", "reasoning": "runtime"}]}

    async def run(source, entry, plan, work, record_video, **kwargs):
        assert "native_prefix" not in kwargs
        executed.append([s.prepare_after_actions for s in plan.scenarios])
        return []
    monkeypatch.setattr("app.services.scene_harness.execute_plan", run)
    results, proof = asyncio.run(evaluate_scenes(
        source=source, entry="index.html", criteria=[{"id": "C1"}], prompt="rally",
        destination=tmp_path / "attempts", harness_id="mock", model_call=model))
    assert results[0]["passed"] and proof["attempt"] == 2 and executed == [[0]]
    assert "prepare_after_actions is unavailable" in builds[1]["repair_feedback"][0]["error"]
