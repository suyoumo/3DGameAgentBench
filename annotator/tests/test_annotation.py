import asyncio
import io
import json
import tarfile
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from annotator_app.bundle import UniqueNames, safe_segment
from annotator_app.config import settings
from annotator_app.database import Base, get_db
from annotator_app.main import app, preview_app
import annotator_app.routers.annotation as annotation_router


@pytest.fixture()
def annotation_clients(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    packs_dir = data_dir / "annotation_packs"
    evidence_dir = data_dir / "annotation_evidence"
    data_dir.mkdir()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(setup())

    async def override_db():
        async with sessions() as session:
            yield session

    monkeypatch.setattr(settings, "data_dir", data_dir)
    monkeypatch.setattr(annotation_router, "PACKS_DIR", packs_dir)
    monkeypatch.setattr(annotation_router, "EVIDENCE_DIR", evidence_dir)
    app.dependency_overrides[get_db] = override_db
    try:
        yield TestClient(app), TestClient(preview_app), packs_dir, evidence_dir
    finally:
        app.dependency_overrides.pop(get_db, None)
        asyncio.run(engine.dispose())


def sample_zip(*, task_names: tuple[str, ...] = ("task_demo",), duplicate_points: bool = False) -> bytes:
    build = "001-model-demo"
    package = {
        "format": "arena-authoring-task-package",
        "builds": [{"adapter_id": "model+demo", "number": 1, "path": f"builds/{build}", "rounds": 1, "checkpoints": 1}],
    }
    rounds = {"rounds": [{
        "id": "round-id", "position": 0, "prompt": "Build it", "turn_type": "build",
        "scoring_points": [{
            "id": "point-uuid", "point_id": "r1-play", "position": 0,
            "category": "new", "operation": "Press W", "expected_result": "Player moves",
        }],
    }]}
    if duplicate_points:
        rounds["rounds"][0]["scoring_points"].append({
            "id": "point-uuid-duplicate", "point_id": "r1-play", "position": 1,
            "category": "new", "operation": "Press D", "expected_result": "Player turns",
        })
    checkpoint = {"entry_path": "rounds/cp1/index.html", "round_position": 1}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        root = "交付包"

        def add(name, data):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            archive.writestr(info, data)

        for task in task_names:
            add(f"{root}/{task}/package.json", json.dumps(package))
            add(f"{root}/{task}/task.json", json.dumps({"title": f"Demo {task}"}))
            add(f"{root}/{task}/rounds-and-scoring.json", json.dumps(rounds))
            add(f"{root}/{task}/builds/{build}/checkpoints/cp1/checkpoint.json", json.dumps(checkpoint))
            add(
                f"{root}/{task}/builds/{build}/checkpoints/cp1/game/rounds/cp1/index.html",
                "<html><body><canvas></canvas><script src='../../assets/_shared/three/build/three.min.js'></script></body></html>",
            )
            add(
                f"{root}/{task}/builds/{build}/checkpoints/cp1/game/assets/_shared/three/build/three.min.js",
                "window.THREE={};",
            )
            add(f"__MACOSX/{root}/{task}/._package.json", b"junk")
        add(f"{root}/.DS_Store", b"junk")
    return output.getvalue()


def sample_tar(*, compressed: bool = True, unsafe: str | None = None) -> bytes:
    output = io.BytesIO()
    mode = "w:gz" if compressed else "w"
    with tarfile.open(fileobj=output, mode=mode) as archive:
        if unsafe:
            info = tarfile.TarInfo("../escape.txt" if unsafe == "traversal" else "bad-link")
            if unsafe == "symlink":
                info.type = tarfile.SYMTYPE; info.linkname = "/etc/passwd"
                archive.addfile(info)
            else:
                data = b"bad"; info.size = len(data); archive.addfile(info, io.BytesIO(data))
        else:
            with zipfile.ZipFile(io.BytesIO(sample_zip())) as source:
                for name in source.namelist():
                    data = source.read(name)
                    info = tarfile.TarInfo(name); info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
            asset = b"shared-glb"
            original = tarfile.TarInfo("交付包/task_demo/shared.glb"); original.size = len(asset)
            archive.addfile(original, io.BytesIO(asset))
            linked = tarfile.TarInfo("交付包/task_demo/shared-copy.glb"); linked.type = tarfile.LNKTYPE; linked.linkname = "交付包/task_demo/shared.glb"
            archive.addfile(linked)
    return output.getvalue()


def import_sample(client):
    response = client.post(
        "/api/annotation/import-zip",
        files={"file": ("sample.zip", sample_zip(), "application/zip")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_tar_import_preserves_hardlinks_and_rejects_unsafe_members(annotation_clients):
    client, _, packs_dir, _ = annotation_clients
    imported = client.post(
        "/api/annotation/import-zip",
        files={"file": ("tasks.tar.gz", sample_tar(), "application/gzip")},
    )
    assert imported.status_code == 200, imported.text
    pack = imported.json()
    first = next((packs_dir / pack["id"]).rglob("shared.glb"))
    linked = next((packs_dir / pack["id"]).rglob("shared-copy.glb"))
    assert (first.stat().st_dev, first.stat().st_ino) == (linked.stat().st_dev, linked.stat().st_ino)
    assert first.stat().st_nlink == 2

    for unsafe in ("traversal", "symlink"):
        response = client.post(
            "/api/annotation/import-zip",
            files={"file": (f"{unsafe}.tar", sample_tar(compressed=False, unsafe=unsafe), "application/x-tar")},
        )
        assert response.status_code == 400
        assert "题目包导入失败" in response.json()["detail"]


def test_import_list_detail_and_duplicate(annotation_clients):
    client, _, packs_dir, _ = annotation_clients
    pack = import_sample(client)
    assert pack["task_count"] == 1
    assert pack["model_count"] == 1
    assert not list(packs_dir.rglob(".DS_Store"))
    assert not list(packs_dir.rglob("._*"))

    rows = client.get("/api/annotation/packs").json()
    assert [row["id"] for row in rows] == [pack["id"]]
    detail = client.get(f"/api/annotation/packs/{pack['id']}").json()
    model = detail["tasks"][0]["models"][0]
    assert model["adapter_id"] == "model+demo"
    assert model["rounds"][0]["scoring_points"][0]["point_id"] == "r1-play"

    duplicate = client.post(
        "/api/annotation/import-zip",
        files={"file": ("again.zip", sample_zip(), "application/zip")},
    )
    assert duplicate.status_code == 409


def test_import_and_scan_report_and_disambiguate_duplicate_point_ids(annotation_clients):
    client, _, packs_dir, _ = annotation_clients
    imported = client.post(
        "/api/annotation/import-zip",
        files={"file": ("duplicates.zip", sample_zip(duplicate_points=True), "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    payload = imported.json()
    points = payload["tasks"][0]["models"][0]["rounds"][0]["scoring_points"]
    assert [point["point_id"] for point in points] == ["r1-play", "r1-play#2"]
    assert payload["warnings"] == [
        "task_demo round 1: duplicate point_id 'r1-play' was imported as 'r1-play#2'"
    ]

    pack_id = payload["id"]
    scan = client.post("/api/annotation/scan")
    assert scan.status_code == 200, scan.text
    assert scan.json()["warnings"] == [{
        "directory": pack_id,
        "pack_id": pack_id,
        "warning": "task_demo round 1: duplicate point_id 'r1-play' was imported as 'r1-play#2'",
    }]
    assert (packs_dir / pack_id).is_dir()


def test_preview_game_assets_recorder_and_traversal(annotation_clients):
    client, preview, _, _ = annotation_clients
    pack = import_sample(client)
    base = f"/annot/{pack['id']}/task_demo/001-model-demo/checkpoints/cp1/game"
    html = preview.get(f"{base}/rounds/cp1/index.html?record=1")
    assert html.status_code == 200
    assert html.headers["content-type"].startswith("text/html")
    assert "/annot-recorder.js" in html.text
    assert preview.get(f"{base}/assets/_shared/three/build/three.min.js").status_code == 200
    recorder = preview.get("/annot-recorder.js")
    assert recorder.status_code == 200
    assert "target.captureStream(30)" in recorder.text
    assert "annotation-evidence" in recorder.text
    assert "arena-popup-scoring" in recorder.text
    assert "annotation-verdict-submit" in recorder.text
    assert "event.origin === controlOrigin" in recorder.text
    assert "录制时间太短" in recorder.text
    assert "部分通过' : '不通过'}需要先附截图或合格录屏" in recorder.text
    assert preview.get(f"{base}/..%2Fcheckpoint.json").status_code in (403, 404)
    assert client.get(f"{base}/rounds/cp1/index.html").status_code == 404


def test_annotation_frontend_has_resize_fullscreen_and_popup_protocol():
    static_dir = annotation_router.RECORDER_PATH.parent
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    app_js = (static_dir / "app.js").read_text(encoding="utf-8")
    recorder_js = (static_dir / "annot-recorder.js").read_text(encoding="utf-8")

    for preset in ("small", "medium", "large", "fluid"):
        assert f'data-size="{preset}"' in html
    assert "annotation-resize-handle" in html
    assert "annotation-fullscreen-btn" in html
    assert "arena-annotation-viewport-v1" in app_js
    assert "pointer-events: none" in (static_dir / "style.css").read_text(encoding="utf-8")
    assert "window.open(annotationArtifactUrl(true, true), '_blank')" in app_js
    assert "annotationPopups.set(popup, session)" in app_js
    assert "event.origin !== trustedPreviewOrigin()" in app_js
    assert "annotation-popup-ready" in app_js
    assert "arena-popup-scoring" in recorder_js
    assert "arena-popup-scoring-collapsed" in recorder_js
    assert "开始单点评分录制" in recorder_js
    assert "开始整场录制" in recorder_js
    assert "整场录制中" in recorder_js
    assert "annotation-clip-submit" in recorder_js
    assert "recordingMode === 'point'" in recorder_js
    assert "annotation-session-panel" in html
    assert "/api/annotation/clips" in app_js
    assert "captureClipFrame" in app_js
    assert "iframe.focus({preventScroll: true})" in app_js
    assert "iframe.contentWindow?.focus()" in app_js
    assert "annotation-recorder-dock" in html and "annotation-recorder-command" in app_js
    assert html.index("annotation-rounds") > html.index("annotation-scoring")
    assert "annotation-round-prompt-text" in html and "round.prompt" in app_js
    assert "annotation-export-preflight" in html and "/api/annotation/export-preflight" in app_js
    assert "annotation-workflow-steps" in html
    assert "MediaRecorder" in recorder_js and ".pause()" in recorder_js and ".resume()" in recorder_js
    assert "recordedTimeMs" in recorder_js and "recorder.state !== 'recording'" in recorder_js
    assert "胶片带" in html and "ensureFilmstrip" in app_js and "popupFilmstripData" in recorder_js
    assert "annotation-input-density" in html
    assert "annotation-clip-save-status" in html and "片段至少 3 秒" in app_js
    assert "renderSessionPanel(); bindAllAnnotationPopups()" in app_js
    assert "arena-annotation-note-draft-v1" in app_js
    assert "data-delete-evidence" in app_js
    assert "event.origin === controlOrigin" in recorder_js
    # Regression contracts for real reviewer feedback: screenshot notes are read from the DOM,
    # completed-point edits do not auto-advance, and capture failures have a manual route.
    assert "const screenshots = {...(current.screenshots || {})}" in app_js
    assert "row.querySelector('[data-shot-note]').value.trim()" in app_js
    assert "focusShotModel" in app_js and "subjective-shot-note-" in app_js
    assert "请先选择或上传代表截图" in app_js and "${shot.url ? '' : 'disabled'}" in app_js
    assert "const wasComplete = annotationVerdictComplete" in app_js
    assert "if (becameComplete) setTimeout(activateNextIncomplete, 80)" in app_js
    assert "annotation-manual-shot-btn" in html and "uploadManualScreenshot" in app_js
    assert "当前取证目标" in html and "已保存到${targetPoint}" in app_js
    assert "这个游戏的画面无法自动截图" in recorder_js and "手动上传截图" in recorder_js
    assert "annotation-point-validation" in app_js and "data-role=\"validation\"" in recorder_js
    assert "内容未变化，已在题目列表中，无需重新导入" in app_js
    assert "扫描失败 ${errors.length} 个" in app_js


def test_verdict_evidence_progress_and_export(annotation_clients):
    client, _, _, evidence_dir = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    saved = client.put("/api/annotation/verdict", json={**coordinate, "verdict": "pass", "note": "moves"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["verdict"] == "pass"

    query = {"pack": pack["id"], "task": "task_demo", "model": "001-model-demo", "annotator": "Alice"}
    loaded = client.get("/api/annotation/verdicts", params=query).json()
    assert loaded["verdicts"][0]["note"] == "moves"

    evidence = client.post(
        "/api/annotation/evidence",
        data={**coordinate, "kind": "inputlog", "duration_ms": "1250"},
        files={"file": ("input.json", b'{"events":[{"type":"keydown","key":"w"}]}', "application/json")},
    )
    assert evidence.status_code == 200, evidence.text
    item = evidence.json()
    assert item["kind"] == "inputlog"
    assert len(list(evidence_dir.rglob("*.json"))) == 1
    assert client.get(item["url"]).content == b'{"events":[{"type":"keydown","key":"w"}]}'

    progress = client.get("/api/annotation/progress", params={"pack": pack["id"], "annotator": "Alice"}).json()
    assert {key: progress[key] for key in ("evaluated", "total", "percent")} == {"evaluated": 1, "total": 1, "percent": 100.0}
    assert progress["score"]["numerator"] == 1 and progress["score"]["denominator"] == 1
    exported = client.get("/api/annotation/export", params={"pack_id": pack["id"], "annotator": "Alice"})
    assert exported.status_code == 200
    payload = exported.json()
    assert payload["format"] == "threejs-arena-annotation-v1"
    point = payload["tasks"][0]["models"][0]["rounds"][0]["scoring_points"][0]
    assert point["verdict"] == "pass"
    assert [point[key] for key in ("pack_id", "task_id", "model_build", "round_position", "scoring_point_id", "annotator_name")] == [
        pack["id"], "task_demo", "001-model-demo", 0, "r1-play", "Alice",
    ]
    assert point["evidence"][0]["kind"] == "inputlog"
    assert point["evidence"][0]["file_path"]
    assert point["evidence"][0]["abs_path"]


def test_bundle_safe_names_and_collisions():
    assert safe_segment("中文/题目") == "unnamed"
    assert safe_segment("a b///c") == "a-b-c"
    names = UniqueNames()
    assert [names.allocate(value) for value in ("中文", "中文", "a/b", "a b")] == [
        "unnamed", "unnamed-2", "a-b", "a-b-2",
    ]


def test_export_bundle_is_self_contained_and_tolerates_missing_evidence(annotation_clients):
    client, _, _, evidence_dir = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice 测试",
    }
    screenshot = client.post(
        "/api/annotation/evidence", data={**coordinate, "kind": "screenshot"},
        files={"file": ("proof.png", b"png-proof", "image/png")},
    )
    assert screenshot.status_code == 200, screenshot.text
    screenshot_path = evidence_dir / screenshot.json()["file_path"]
    valid_log = client.post(
        "/api/annotation/evidence", data={**coordinate, "kind": "inputlog", "duration_ms": "4000"},
        files={"file": ("input.json", b'{"events":[{"type":"keydown","key":"w"}]}', "application/json")},
    )
    assert valid_log.status_code == 200, valid_log.text
    video = client.post(
        "/api/annotation/evidence", data={**coordinate, "kind": "video", "duration_ms": "4000"},
        files={"file": ("video.webm", b"video-evidence", "video/webm")},
    )
    assert video.status_code == 200, video.text
    verdict = client.put(
        "/api/annotation/verdict",
        json={**coordinate, "verdict": "fail", "note": "按下 W 后角色完全没有移动反馈"},
    )
    assert verdict.status_code == 200, verdict.text
    shot = client.post(
        "/api/annotation/subjective/evidence",
        data={"pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo", "annotator_name": "Alice 测试"},
        files={"file": ("representative.png", b"subjective-png", "image/png")},
    )
    assert shot.status_code == 200, shot.text
    subjective = client.put("/api/annotation/subjective", json={
        "pack_id": pack["id"], "task_id": "task_demo", "annotator_name": "Alice 测试",
        "game_category": "动作", "dimensions": {
            "visual": {"scores": {"001-model-demo": 5}, "reason": "画面完整"},
            "audio": {"scores": {"001-model-demo": None}, "reason": "没有音频"},
            "gameplay": {"scores": {"001-model-demo": 4}, "reason": "玩法完整"},
            "controls": {"scores": {"001-model-demo": 3}, "reason": "控制可用"},
            "appeal": {"scores": {"001-model-demo": 4}, "reason": "有吸引力"},
        },
        "screenshots": {"001-model-demo": shot.json()},
        "conclusion": {"best_model": "001-model-demo", "best_reason": "整体最好"},
    })
    assert subjective.status_code == 200, subjective.text

    screenshot_path.unlink()
    response = client.get(
        "/api/annotation/export-bundle",
        params={"pack_id": pack["id"], "annotator": "Alice 测试"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["x-annotation-large-bundle"] == "false"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        root = names[0].split("/", 1)[0]
        prefix = f"{root}/task_demo/001-model-demo/cp1"
        assert f"{root}/README.md" in names
        assert f"{root}/SUMMARY.md" in names
        assert f"{root}/annotation.json" in names
        assert f"{root}/task_demo/_task.md" in names
        assert f"{root}/task_demo/001-model-demo/_model.md" in names
        assert f"{root}/task_demo/_subjective/001-model-demo.png" in names
        assert f"{prefix}/_prompt.md" in names
        assert f"{prefix}/_round.md" in names
        assert f"{prefix}/01-r1-play/verdict.json" in names
        assert f"{prefix}/01-r1-play/02-video.webm" in names
        assert f"{prefix}/01-r1-play/02-input.json" in names
        assert f"{prefix}/01-r1-play/01-screenshot.png" not in names
        document = json.loads(archive.read(f"{root}/annotation.json"))
        point = document["tasks"][0]["models"][0]["rounds"][0]["scoring_points"][0]
        assert document["bundle_version"] == "annotation-bundle-v1"
        assert point["operation"] == "Press W"
        assert point["expected_result"] == "Player moves"
        assert point["evidence"][0]["missing"] is True
        assert point["evidence"][0]["rel_path"].endswith("01-r1-play/01-screenshot.png")
        for item in point["evidence"]:
            if not item["missing"]:
                assert f"{root}/{item['rel_path']}" in names
        summary = archive.read(f"{root}/SUMMARY.md").decode()
        task_md = archive.read(f"{root}/task_demo/_task.md").decode()
        model_md = archive.read(f"{root}/task_demo/001-model-demo/_model.md").decode()
        round_md = archive.read(f"{prefix}/_round.md").decode()
        verdict_doc = json.loads(archive.read(f"{prefix}/01-r1-play/verdict.json"))
        readme = archive.read(f"{root}/README.md").decode()
        prompt = archive.read(f"{prefix}/_prompt.md").decode()
        assert "证据文件缺失" in summary and "整体分数" in summary and "部分通过" in summary
        assert "本题总分" in task_md and "模型总分" in model_md
        assert "本轮分数" in round_md and "不通过" in round_md and "Press W" in round_md and "Player moves" in round_md
        assert verdict_doc["score"]["numerator"] == 0 and verdict_doc["score"]["denominator"] == 1
        assert "无需安装或运行标注器" in readme
        assert "Build it" in prompt


def test_selective_exports_filter_tasks_and_self_describe_scope(annotation_clients):
    client, _, _, _ = annotation_clients
    response = client.post(
        "/api/annotation/import-zip",
        files={"file": ("multi.zip", sample_zip(task_names=("task_one", "task_two")), "application/zip")},
    )
    assert response.status_code == 200, response.text
    pack = response.json()
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_one", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    assert client.put("/api/annotation/verdict", json={**coordinate, "verdict": "pass"}).status_code == 200

    full = client.get("/api/annotation/export", params={"pack_id": pack["id"], "annotator": "Alice"})
    assert full.status_code == 200
    full_doc = full.json()
    assert {task["task_id"] for task in full_doc["tasks"]} == {"task_one", "task_two"}
    assert full_doc["scope"] == {
        "selected_tasks": ["task_one", "task_two"], "omitted_tasks": [],
        "total_tasks_in_pack": 2, "partial": False,
    }
    assert full_doc["progress"] == {"evaluated": 1, "total": 2, "percent": 50.0}

    subset = client.get(
        "/api/annotation/export",
        params=[("pack_id", pack["id"]), ("annotator", "Alice"), ("tasks", "task_one")],
    )
    assert subset.status_code == 200, subset.text
    subset_doc = subset.json()
    assert [task["task_id"] for task in subset_doc["tasks"]] == ["task_one"]
    assert subset_doc["scope"]["partial"] is True
    assert subset_doc["scope"]["omitted_tasks"] == ["task_two"]
    assert subset_doc["progress"] == {"evaluated": 1, "total": 1, "percent": 100.0}
    assert "1of2tasks" in subset.headers["content-disposition"]

    bundle = client.get(
        "/api/annotation/export-bundle",
        params=[("pack_id", pack["id"]), ("annotator", "Alice"), ("tasks", "task_one")],
    )
    assert bundle.status_code == 200, bundle.text
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        root = archive.namelist()[0].split("/", 1)[0]
        names = archive.namelist()
        assert f"{root}/task_one/_task.md" in names
        assert not any(name.startswith(f"{root}/task_two/") for name in names)
        summary = archive.read(f"{root}/SUMMARY.md").decode()
        readme = archive.read(f"{root}/README.md").decode()
        document = json.loads(archive.read(f"{root}/annotation.json"))
        assert "本次导出 **1 题**（数据包共 2 题，选择性导出）" in summary
        assert "`task_two`" in summary and "不在本次交付范围内" in summary
        assert "选择性导出" in readme
        assert document["scope"]["selected_tasks"] == ["task_one"]
        assert document["progress"]["total"] == 1

    invalid = client.get(
        "/api/annotation/export",
        params=[("pack_id", pack["id"]), ("annotator", "Alice"), ("tasks", "missing")],
    )
    assert invalid.status_code == 422
    assert "missing" in invalid.json()["detail"]
    empty = client.get(
        f"/api/annotation/export?pack_id={pack['id']}&annotator=Alice&tasks=",
    )
    assert empty.status_code == 422
    progress = client.get(
        "/api/annotation/progress/tasks", params={"pack": pack["id"], "annotator": "Alice"},
    ).json()
    assert [(row["task_id"], row["evaluated"], row["total"]) for row in progress["tasks"]] == [
        ("task_one", 1, 1), ("task_two", 0, 1),
    ]


def test_export_preflight_reports_objective_and_subjective_missing_fields(annotation_clients):
    client, _, _, _ = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    pending = client.get("/api/annotation/export-preflight", params={"pack_id": pack["id"], "annotator": "Alice"})
    assert pending.status_code == 200
    task = pending.json()["tasks"][0]
    assert task["objective_missing"] == 1
    assert task["subjective_status"] == "missing"
    assert "缺 5 个维度的横向理由" in task["subjective_missing"]
    assert "缺 1 个模型的代表截图" in task["subjective_missing"]
    assert "缺最佳结果" in task["subjective_missing"]

    assert client.put("/api/annotation/verdict", json={**coordinate, "verdict": "pass"}).status_code == 200
    partial = client.put("/api/annotation/subjective", json={
        "pack_id": pack["id"], "task_id": "task_demo", "annotator_name": "Alice",
        "game_category": "动作", "dimensions": {}, "screenshots": {}, "conclusion": {},
    })
    assert partial.status_code == 200
    result = client.get("/api/annotation/export-preflight", params={"pack_id": pack["id"], "annotator": "Alice"}).json()
    assert result["objective_missing"] == 0
    assert result["subjective_incomplete_tasks"] == 1
    assert result["tasks"][0]["subjective_status"] == "partial"


def test_verdict_quality_rules_and_legacy_na(annotation_clients):
    client, _, _, _ = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }

    short = client.put("/api/annotation/verdict", json={**coordinate, "verdict": "fail", "note": "差"})
    assert short.status_code == 422
    assert "备注请具体描述" in short.json()["detail"]

    missing_evidence = client.put(
        "/api/annotation/verdict",
        json={**coordinate, "verdict": "fail", "note": "按下 W 后角色完全没有移动反馈"},
    )
    assert missing_evidence.status_code == 422
    assert "需要附一张截图或一段录屏" in missing_evidence.json()["detail"]

    screenshot = client.post(
        "/api/annotation/evidence",
        data={**coordinate, "kind": "screenshot"},
        files={"file": ("screen.png", b"not-empty-png", "image/png")},
    )
    assert screenshot.status_code == 200, screenshot.text
    saved = client.put(
        "/api/annotation/verdict",
        json={**coordinate, "verdict": "fail", "note": "按下 W 后角色完全没有移动反馈"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["verdict"] == "fail"

    unknown = client.put(
        "/api/annotation/verdict",
        json={
            **coordinate, "verdict": "na", "note": "模型资产始终显示加载失败无法进行判断",
            "note_category": "资源/资产加载问题导致无法判定",
        },
    )
    assert unknown.status_code == 200, unknown.text
    assert unknown.json()["verdict"] == "unknown"
    assert unknown.json()["note_category"] == "资源/资产加载问题导致无法判定"


def test_evidence_quality_rules(annotation_clients):
    client, _, _, _ = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    too_short = client.post(
        "/api/annotation/evidence",
        data={**coordinate, "kind": "video", "duration_ms": "1000"},
        files={"file": ("video.webm", b"video", "video/webm")},
    )
    assert too_short.status_code == 422
    assert "录制时间太短" in too_short.json()["detail"]
    empty_log = client.post(
        "/api/annotation/evidence",
        data={**coordinate, "kind": "inputlog", "duration_ms": "4000"},
        files={"file": ("input.json", b'{"events":[]}', "application/json")},
    )
    assert empty_log.status_code == 422
    assert "没有记录到键盘/鼠标操作" in empty_log.json()["detail"]
    valid_log = client.post(
        "/api/annotation/evidence",
        data={**coordinate, "kind": "inputlog", "duration_ms": "4000"},
        files={"file": ("input.json", b'{"events":[{"type":"click"}]}', "application/json")},
    )
    assert valid_log.status_code == 200, valid_log.text
    video = client.post(
        "/api/annotation/evidence",
        data={**coordinate, "kind": "video", "duration_ms": "4000"},
        files={"file": ("video.webm", b"video", "video/webm")},
    )
    assert video.status_code == 200, video.text
    deleted = client.delete(f"/api/annotation/evidence/{video.json()['id']}")
    assert deleted.status_code == 200, deleted.text
    assert set(deleted.json()["deleted_evidence_ids"]) == {video.json()["id"], valid_log.json()["id"]}
    assert client.get(video.json()["url"]).status_code == 404
    assert client.get(valid_log.json()["url"]).status_code == 404


def upload_session_pair(client, coordinate, *, duration_ms=12000, token="session_group:test"):
    session_coordinate = {**coordinate, "scoring_point_id": "__session__"}
    log = {
        "format": "threejs-arena-inputlog-v1",
        "duration_ms": duration_ms,
        "events": [
            {"type": "keydown", "key": "w", "t_ms": 1200},
            {"type": "keyup", "key": "w", "t_ms": 3600},
            {"type": "mousedown", "button": 0, "t_ms": 7200},
            {"type": "mouseup", "button": 0, "t_ms": 9600},
        ],
    }
    inputlog = client.post(
        "/api/annotation/evidence",
        data={**session_coordinate, "kind": "session_inputlog", "duration_ms": str(duration_ms), "note": token},
        files={"file": ("session.json", json.dumps(log).encode(), "application/json")},
    )
    assert inputlog.status_code == 200, inputlog.text
    video = client.post(
        "/api/annotation/evidence",
        data={**session_coordinate, "kind": "session_video", "duration_ms": str(duration_ms), "note": token},
        files={"file": ("session.webm", b"session-video", "video/webm")},
    )
    assert video.status_code == 200, video.text
    return video.json(), inputlog.json()


def test_session_clip_validation_slicing_quality_gate_and_compatibility(annotation_clients):
    client, _, _, _ = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    video, inputlog = upload_session_pair(client, coordinate)
    base = {
        **coordinate,
        "source_evidence_id": video["id"],
        "source_inputlog_id": inputlog["id"],
    }

    invalid_ranges = [
        ({"start_ms": -1, "end_ms": 4000}, "0 <= start_ms"),
        ({"start_ms": 1000, "end_ms": 1000}, "start_ms < end_ms"),
        ({"start_ms": 1000, "end_ms": 2500}, "至少 3 秒"),
        ({"start_ms": 9000, "end_ms": 13000}, "超出整场录像时长"),
        ({"start_ms": 4000, "end_ms": 7000}, "没有有效键盘/鼠标操作"),
    ]
    for interval, message in invalid_ranges:
        response = client.post("/api/annotation/clips", data={**base, **interval})
        assert response.status_code == 422, response.text
        assert message in response.json()["detail"]

    clip = client.post(
        "/api/annotation/clips",
        data={**base, "start_ms": 1000, "end_ms": 4000, "note": "移动阶段"},
        files={"frame": ("frame.png", b"clip-frame", "image/png")},
    )
    assert clip.status_code == 200, clip.text
    item = clip.json()
    assert item["kind"] == "session_clip"
    assert item["frame_url"]
    sliced = client.get(item["inputlog_url"]).json()
    assert [(event["source_t_ms"], event["t_ms"]) for event in sliced["events"]] == [
        (1200, 200), (3600, 2600),
    ]
    assert client.get(item["frame_url"]).content == b"clip-frame"

    fail = client.put(
        "/api/annotation/verdict",
        json={**coordinate, "verdict": "fail", "note": "按下 W 后移动结果与预期明显不一致"},
    )
    assert fail.status_code == 200, fail.text
    loaded = client.get("/api/annotation/verdicts", params={
        "pack": pack["id"], "task": "task_demo", "model": "001-model-demo", "annotator": "Alice",
    }).json()
    assert len(loaded["clips"]) == 1
    assert {item["kind"] for item in loaded["evidence"]} == {"session_video", "session_inputlog"}

    legacy = client.post(
        "/api/annotation/evidence", data={**coordinate, "kind": "screenshot"},
        files={"file": ("legacy.png", b"legacy", "image/png")},
    )
    assert legacy.status_code == 200
    assert client.get(legacy.json()["url"]).content == b"legacy"


def test_session_clips_export_session_once_and_reference_intervals(annotation_clients):
    client, _, _, _ = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    video, inputlog = upload_session_pair(client, coordinate)
    for start_ms, end_ms in ((1000, 4000), (7000, 10000)):
        response = client.post(
            "/api/annotation/clips",
            data={
                **coordinate, "source_evidence_id": video["id"], "source_inputlog_id": inputlog["id"],
                "start_ms": start_ms, "end_ms": end_ms,
            },
            files={"frame": ("frame.png", f"frame-{start_ms}".encode(), "image/png")},
        )
        assert response.status_code == 200, response.text
    verdict = client.put(
        "/api/annotation/verdict",
        json={**coordinate, "verdict": "fail", "note": "两个阶段均出现与预期不一致的交互反馈"},
    )
    assert verdict.status_code == 200, verdict.text

    exported = client.get("/api/annotation/export", params={"pack_id": pack["id"], "annotator": "Alice"})
    assert exported.status_code == 200
    point = exported.json()["tasks"][0]["models"][0]["rounds"][0]["scoring_points"][0]
    assert [(clip["start_ms"], clip["end_ms"]) for clip in point["clips"]] == [(1000, 4000), (7000, 10000)]

    bundle = client.get("/api/annotation/export-bundle", params={"pack_id": pack["id"], "annotator": "Alice"})
    assert bundle.status_code == 200, bundle.text
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        names = archive.namelist()
        root = names[0].split("/", 1)[0]
        prefix = f"{root}/task_demo/001-model-demo/cp1"
        session_videos = [name for name in names if name.startswith(f"{prefix}/_session/") and name.endswith(".webm")]
        assert session_videos == [f"{prefix}/_session/session-01.webm"]
        assert f"{prefix}/_session/session-01-inputlog.json" in names
        assert f"{prefix}/01-r1-play/01-clip-input.json" in names
        assert f"{prefix}/01-r1-play/02-clip-input.json" in names
        assert f"{prefix}/01-r1-play/01-clip-frame.png" in names
        assert f"{prefix}/01-r1-play/02-clip-frame.png" in names
        round_md = archive.read(f"{prefix}/_round.md").decode()
        assert "整场录像" in round_md and "00:01–00:04" in round_md and "00:07–00:10" in round_md
        verdict_json = json.loads(archive.read(f"{prefix}/01-r1-play/verdict.json"))
        assert verdict_json["clips"][0]["source_rel_path"] == "../_session/session-01.webm"
        document = json.loads(archive.read(f"{root}/annotation.json"))
        clips = document["tasks"][0]["models"][0]["rounds"][0]["scoring_points"][0]["clips"]
        assert all(clip["source_rel_path"] == "../_session/session-01.webm" for clip in clips)
        readme = archive.read(f"{root}/README.md").decode()
        assert "每条只存一份" in readme


def test_multiple_sessions_delete_impact_and_unreferenced_export_filter(annotation_clients):
    client, _, _, evidence_dir = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    used_video, used_log = upload_session_pair(client, coordinate, token="session_group:used")
    unused_video, unused_log = upload_session_pair(client, coordinate, token="session_group:unused")
    clip = client.post("/api/annotation/clips", data={
        **coordinate, "source_evidence_id": used_video["id"], "source_inputlog_id": used_log["id"],
        "start_ms": 1000, "end_ms": 4000,
    })
    assert clip.status_code == 200, clip.text

    used_impact = client.get(f"/api/annotation/sessions/{used_video['id']}/impact")
    assert used_impact.status_code == 200
    assert used_impact.json()["clip_count"] == 1
    refused = client.delete(f"/api/annotation/sessions/{used_video['id']}")
    assert refused.status_code == 409
    assert refused.json()["detail"]["scoring_point_ids"] == ["r1-play"]

    unused_impact = client.get(f"/api/annotation/sessions/{unused_video['id']}/impact").json()
    assert unused_impact["clip_count"] == 0
    removed = client.delete(f"/api/annotation/sessions/{unused_video['id']}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["deleted_clip_count"] == 0
    assert not (evidence_dir / unused_video["file_path"]).exists()
    assert not (evidence_dir / unused_log["file_path"]).exists()

    extra_video, _ = upload_session_pair(client, coordinate, token="session_group:export-unused")
    bundle = client.get("/api/annotation/export-bundle", params={"pack_id": pack["id"], "annotator": "Alice"})
    assert bundle.status_code == 200, bundle.text
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        names = archive.namelist()
        root = names[0].split("/", 1)[0]
        prefix = f"{root}/task_demo/001-model-demo/cp1"
        assert [name for name in names if name.startswith(f"{prefix}/_session/") and name.endswith(".webm")] == [
            f"{prefix}/_session/session-01.webm"
        ]
        summary = archive.read(f"{root}/SUMMARY.md").decode()
        assert "1 条" in summary and "默认已从导出包排除" in summary
        document = json.loads(archive.read(f"{root}/annotation.json"))
        assert document["bundle_stats"]["excluded_unreferenced_sessions"] == 1
        assert document["bundle_stats"]["excluded_unreferenced_session_bytes"] >= len(b"session-video")
        clip_doc = document["tasks"][0]["models"][0]["rounds"][0]["scoring_points"][0]["clips"][0]
        assert clip_doc["source_rel_path"] == "../_session/session-01.webm"
    assert (evidence_dir / extra_video["file_path"]).exists()

    cascaded = client.delete(f"/api/annotation/sessions/{used_video['id']}", params={"cascade": "true"})
    assert cascaded.status_code == 200, cascaded.text
    assert cascaded.json()["deleted_clip_count"] == 1
    loaded = client.get("/api/annotation/verdicts", params={
        "pack": pack["id"], "task": "task_demo", "model": "001-model-demo", "annotator": "Alice",
    }).json()
    assert loaded["clips"] == []


def test_subjective_scoring_summary_screenshot_and_export(annotation_clients):
    client, _, _, _ = annotation_clients
    pack = import_sample(client)
    base = {"pack_id": pack["id"], "task_id": "task_demo", "annotator_name": "Alice"}
    screenshot = client.post(
        "/api/annotation/subjective/evidence",
        data={**base, "model_build": "001-model-demo", "note": "末轮完整画面"},
        files={"file": ("representative.png", b"png", "image/png")},
    )
    assert screenshot.status_code == 200, screenshot.text
    shot = screenshot.json()
    dimensions = {
        "visual": {"scores": {"001-model-demo": 5}, "reason": "画面最完整"},
        "audio": {"scores": {"001-model-demo": None}, "reason": "本题没有音频"},
        "gameplay": {"scores": {"001-model-demo": 4}, "reason": "核心流程完整"},
        "controls": {"scores": {"001-model-demo": 3}, "reason": "操作基本顺畅"},
        "appeal": {"scores": {"001-model-demo": 4}, "reason": "愿意继续体验"},
    }
    saved = client.put(
        "/api/annotation/subjective",
        json={
            **base, "game_category": "动作", "dimensions": dimensions,
            "screenshots": {"001-model-demo": {**shot, "note": "末轮完整画面"}},
            "conclusion": {
                "best_model": "001-model-demo", "best_reason": "整体完成度最高",
                "other_weaknesses": "无其他模型", "objective_gap": "操作手感差异",
                "other_notes": "",
            },
        },
    )
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert payload["summary"][0]["average"] == 4.0
    assert payload["summary"][0]["rank"] == 1
    assert payload["screenshots"]["001-model-demo"]["abs_path"]

    exported = client.get("/api/annotation/export", params={"pack_id": pack["id"], "annotator": "Alice"})
    assert exported.status_code == 200
    document = exported.json()
    assert document["evidence_root"]
    assert document["pack_root"]
    subjective = document["tasks"][0]["subjective"]
    assert subjective["summary"][0]["average"] == 4.0
    assert subjective["screenshots"]["001-model-demo"]["abs_path"]


def test_scan_preplaced_pack(annotation_clients):
    client, _, packs_dir, _ = annotation_clients
    preplaced = packs_dir / "preplaced-pack"
    with zipfile.ZipFile(io.BytesIO(sample_zip())) as archive:
        archive.extractall(preplaced)
    result = client.post("/api/annotation/scan")
    assert result.status_code == 200, result.text
    assert result.json()["registered"] == ["preplaced-pack"]
    assert result.json()["updated"] == []
    detail = client.get("/api/annotation/packs/preplaced-pack").json()
    assert detail["task_count"] == 1
    unchanged = client.post("/api/annotation/scan").json()
    assert unchanged["registered"] == []
    assert unchanged["updated"] == []
    assert unchanged["skipped"] == [{
        "directory": "preplaced-pack", "pack_id": "preplaced-pack", "reason": "unchanged",
        "message": "内容未变化，已在题目列表中，无需重新导入",
    }]
    assert unchanged["errors"] == []
    assert client.get("/api/annotation/packs/preplaced-pack").status_code == 200
    assert any(item["id"] == "preplaced-pack" for item in client.get("/api/annotation/packs").json())


def test_scan_reports_invalid_directory_as_error_not_benign_skip(annotation_clients):
    client, _, packs_dir, _ = annotation_clients
    invalid = packs_dir / "broken-pack"
    invalid.mkdir(parents=True)
    (invalid / "readme.txt").write_text("not a package", encoding="utf-8")
    result = client.post("/api/annotation/scan")
    assert result.status_code == 200
    payload = result.json()
    assert payload["skipped"] == []
    assert payload["errors"] == [{"directory": "broken-pack", "reason": "No annotation package metadata found"}]


def test_scan_refreshes_changed_metadata_and_preserves_annotations(annotation_clients):
    client, _, packs_dir, evidence_dir = annotation_clients
    preplaced = packs_dir / "refresh-pack"
    with zipfile.ZipFile(io.BytesIO(sample_zip())) as archive:
        archive.extractall(preplaced)
    first = client.post("/api/annotation/scan").json()
    assert first["registered"] == ["refresh-pack"]

    coordinate = {
        "pack_id": "refresh-pack", "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    verdict = client.put("/api/annotation/verdict", json={**coordinate, "verdict": "pass"})
    assert verdict.status_code == 200, verdict.text
    evidence = client.post(
        "/api/annotation/evidence", data={**coordinate, "kind": "screenshot"},
        files={"file": ("proof.png", b"png", "image/png")},
    )
    assert evidence.status_code == 200, evidence.text
    subjective = client.put("/api/annotation/subjective", json={
        "pack_id": "refresh-pack", "task_id": "task_demo", "annotator_name": "Alice",
        "game_category": "动作", "dimensions": {}, "screenshots": {}, "conclusion": {},
    })
    assert subjective.status_code == 200, subjective.text

    task_file = next(preplaced.rglob("task.json"))
    task_doc = json.loads(task_file.read_text())
    task_doc["title"] = "Refreshed task"
    task_file.write_text(json.dumps(task_doc), encoding="utf-8")
    rounds_file = next(preplaced.rglob("rounds-and-scoring.json"))
    rounds_doc = json.loads(rounds_file.read_text())
    rounds_doc["rounds"][0]["scoring_points"][0]["point_id"] = "r1-new"
    rounds_file.write_text(json.dumps(rounds_doc), encoding="utf-8")

    refreshed = client.post("/api/annotation/scan")
    assert refreshed.status_code == 200, refreshed.text
    payload = refreshed.json()
    assert payload["registered"] == []
    assert payload["skipped"] == []
    assert len(payload["updated"]) == 1
    assert payload["updated"][0]["id"] == "refresh-pack"
    assert payload["updated"][0]["old_fingerprint"] != payload["updated"][0]["new_fingerprint"]
    assert payload["updated"][0]["orphaned_verdicts"] == 1

    detail = client.get("/api/annotation/packs/refresh-pack").json()
    assert detail["tasks"][0]["title"] == "Refreshed task"
    assert detail["tasks"][0]["models"][0]["rounds"][0]["scoring_points"][0]["point_id"] == "r1-new"
    assert client.get("/api/annotation/progress", params={"pack": "refresh-pack", "annotator": "Alice"}).json()["evaluated"] == 0
    assert len(list(evidence_dir.rglob("*.png"))) == 1
    export = client.get("/api/annotation/export", params={"pack_id": "refresh-pack", "annotator": "Alice"}).json()
    assert export["tasks"][0]["subjective"]["game_category"] == "动作"


def test_objective_score_examples_partial_zero_and_unevaluated():
    from annotator_app.scoring import objective_score, score_text

    assert objective_score(["pass"] * 3 + ["fail"] * 7)["numerator"] == 3
    assert objective_score(["pass"] * 3 + ["fail"] * 7)["denominator"] == 10
    user_example = objective_score(["pass"] * 3 + ["unknown"] + ["fail"] * 6)
    assert (user_example["numerator"], user_example["denominator"]) == (3, 9)
    partial = objective_score(["pass", "partial", "fail", None])
    assert (partial["numerator"], partial["denominator"], partial["unevaluated"]) == (1.5, 4, 1)
    round_a = ["pass", "partial", "fail"]
    round_b = ["pass", "unknown", None]
    model_a = objective_score(round_a + round_b)
    model_b = objective_score(["partial", "fail"])
    task_a = objective_score(round_a + round_b + ["partial", "fail"])
    overall = objective_score(round_a + round_b + ["partial", "fail"] + ["pass", "pass"])
    assert (model_a["numerator"], model_a["denominator"], model_a["unevaluated"]) == (2.5, 5, 1)
    assert (model_b["numerator"], model_b["denominator"]) == (0.5, 2)
    assert (task_a["numerator"], task_a["denominator"]) == (3.0, 7)
    assert (overall["numerator"], overall["denominator"]) == (5.0, 9)
    all_unknown = objective_score(["unknown", "unknown"])
    assert all_unknown["score"] is None
    assert score_text(all_unknown) == "无法计算（2 个点全部无法判断）"
    assert score_text(partial) == "1.5/4（还有 1 点未评；无法判断 0 点）"


def test_partial_quality_gate_and_score_aggregation(annotation_clients):
    client, _, packs_dir, _ = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    assert client.put("/api/annotation/verdict", json={**coordinate, "verdict": "partial", "note": "已经满足一部分但缺少完整交互反馈"}).status_code == 422
    assert client.put("/api/annotation/verdict", json={**coordinate, "verdict": "partial", "note": "不行"}).status_code == 422
    shot = client.post(
        "/api/annotation/evidence", data={**coordinate, "kind": "screenshot"},
        files={"file": ("partial.jpg", b"jpeg", "image/jpeg")},
    )
    assert shot.status_code == 200, shot.text
    assert shot.json()["file_path"].endswith(".jpg")
    saved = client.put("/api/annotation/verdict", json={**coordinate, "verdict": "partial", "note": "已经满足一部分但缺少完整交互反馈"})
    assert saved.status_code == 200 and saved.json()["verdict"] == "partial"
    score = client.get("/api/annotation/scores", params={"pack": pack["id"], "annotator": "Alice"}).json()
    assert score["score"]["numerator"] == 0.5
    assert score["score"]["denominator"] == 1
    assert score["tasks"][0]["models"][0]["rounds"][0]["score"]["partial"] == 1
    exported = client.get("/api/annotation/export", params={"pack_id": pack["id"], "annotator": "Alice"}).json()
    assert exported["score"]["numerator"] == 0.5
    assert exported["tasks"][0]["models"][0]["rounds"][0]["score"]["partial"] == 1
    assert exported["tasks"][0]["models"][0]["rounds"][0]["scoring_points"][0]["score"]["numerator"] == 0.5


def test_partial_accepts_valid_clip_as_evidence(annotation_clients):
    client, _, packs_dir, _ = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    session_coordinate = {**coordinate, "scoring_point_id": "__session__"}
    video = client.post(
        "/api/annotation/evidence", data={**session_coordinate, "kind": "session_video", "duration_ms": "10000"},
        files={"file": ("session.webm", b"video", "video/webm")},
    ).json()
    log = client.post(
        "/api/annotation/evidence", data={**session_coordinate, "kind": "session_inputlog", "duration_ms": "10000"},
        files={"file": ("session.json", b'{"duration_ms":10000,"events":[{"type":"keydown","key":"w","t_ms":4000}]}', "application/json")},
    ).json()
    clip = client.post("/api/annotation/clips", data={**coordinate, "source_evidence_id": video["id"], "source_inputlog_id": log["id"], "start_ms": "3000", "end_ms": "7000"})
    assert clip.status_code == 200, clip.text
    saved = client.put("/api/annotation/verdict", json={**coordinate, "verdict": "partial", "note": "部分功能生效但仍缺少预期的完整响应"})
    assert saved.status_code == 200, saved.text


def test_management_aliases_annotators_pack_impact_and_jpeg_subjective(annotation_clients):
    client, _, packs_dir, _ = annotation_clients
    pack = import_sample(client)
    coordinate = {
        "pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo",
        "round_position": 0, "scoring_point_id": "r1-play", "annotator_name": "Alice",
    }
    assert client.put("/api/annotation/verdict", json={**coordinate, "verdict": "pass"}).status_code == 200
    assert client.get("/api/annotation/progress", params={"pack_id": pack["id"], "annotator": "Alice"}).json()["evaluated"] == 1
    assert client.get("/api/annotation/progress/tasks", params={"pack_id": pack["id"], "annotator": "Alice"}).json()["tasks"][0]["evaluated"] == 1
    assert client.get("/api/annotation/export-preflight", params={"pack": pack["id"], "annotator": "Alice"}).status_code == 200
    assert client.get("/api/annotation/annotators").json()["annotators"] == ["Alice"]

    image = client.post(
        "/api/annotation/subjective/evidence",
        data={"pack_id": pack["id"], "task_id": "task_demo", "model_build": "001-model-demo", "annotator_name": "Alice"},
        files={"file": ("representative.jpg", b"jpeg", "image/jpeg")},
    )
    assert image.status_code == 200, image.text
    assert image.json()["file_path"].endswith(".jpg")
    impact = client.get(f"/api/annotation/packs/{pack['id']}/impact")
    assert impact.status_code == 200
    assert impact.json()["verdicts"] == 1 and impact.json()["evidence"] == 1
    assert client.delete(f"/api/annotation/packs/{pack['id']}").status_code == 409
    deleted = client.delete(f"/api/annotation/packs/{pack['id']}", params={"confirm": "true"})
    assert deleted.status_code == 200, deleted.text
    assert not (packs_dir / pack["id"]).exists()
    assert client.get(f"/api/annotation/packs/{pack['id']}").status_code == 404


def test_zip_traversal_is_rejected(annotation_clients):
    client, _, _, _ = annotation_clients
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("../outside.txt", "bad")
    response = client.post(
        "/api/annotation/import-zip",
        files={"file": ("bad.zip", output.getvalue(), "application/zip")},
    )
    assert response.status_code == 400
    assert "Unsafe archive member" in response.json()["detail"]


def test_annotator_code_zip_gets_human_readable_error(annotation_clients):
    client, _, _, _ = annotation_clients
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("annotator_app/main.py", "print('app')")
        archive.writestr("pyproject.toml", "[project]")
        archive.writestr("start.sh", "#!/bin/sh")
    response = client.post(
        "/api/annotation/import-zip",
        files={"file": ("3DGameAgentBench-Annotator.zip", output.getvalue(), "application/zip")},
    )
    assert response.status_code == 400
    assert "标注器代码包，不是题目包" in response.json()["detail"]


def test_raw_asset_zip_gets_helpful_conversion_skill_error(annotation_clients):
    client, _, _, _ = annotation_clients
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("raw/rouds/cp1/index.html", "<canvas></canvas>")
        archive.writestr("raw/assets/model.glb", b"glb")
    response = client.post(
        "/api/annotation/import-zip",
        files={"file": ("raw-assets.zip", output.getvalue(), "application/zip")},
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "不是可直接导入的标准题目包" in detail
    assert "annotation-pack-convert skill" in detail
