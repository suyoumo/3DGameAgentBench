from copy import deepcopy
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import sys

import pytest

from app.services.evaluation_record_report import (
    inspect_evidence, render_evaluation_record, review_index,
)
from scripts import report_evaluation_record as cli


def manifest(path="answer.json", sha256=None):
    return {"schema": "visual-review-index/v1", "scope": "Local nonblind review",
            "experiments": [{"id": "experiment-1", "entries": [{
                "id": "case-1", "original_verdict": "PASS",
                "classification": "CONFIRMED_FALSE_PASS",
                "finding": "<script>alert('review')</script>",
                "score_effect": "Original answer retained",
                "action": "Inspect the real screenshot",
                "evidence": [{"role": "Parsed answer", "path": path,
                              "hash_object": "file_bytes", "sha256": sha256}],
            }]}]}


def report():
    return {"generated_at": "2026-11-09", "all_recorded": {"calls": 1},
            "by_model": [], "record_issues": [], "calls": [{
                "call_key": "test", "invocation_id": "id", "role": "judgment",
                "requested_model": "<img src=x onerror=alert(1)>", "actual_model": None,
                "status": "completed", "host_valid": True,
                "generation": {"temperature": 0},
                "request_parameters": {"sent": True, "fields": {"seed": 123}},
                "usage": {"total_tokens": None}, "duration_seconds": 1,
                "evidence": {"answer": "answer.json"},
            }]}


class ParsedHTML(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags, self.links, self.elements = [], [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.elements.append((tag, dict(attrs)))
        if tag == "a":
            self.links.append(dict(attrs)["href"])


def capture(work, *, hashed=True):
    (work / "videos").mkdir(parents=True)
    (work / "screenshots").mkdir()
    (work / "videos/scene.webm").write_bytes(b"retained video bytes")
    (work / "screenshots/scene.png").write_bytes(b"retained screenshot bytes")
    runtime = [{
        "id": "scene-1", "criterion_id": "T001", "goal": "<script>runtime goal</script>",
        "video": "videos/scene.webm",
        "actions": [{"action_index": 0, "action": {"kind": "press", "key": "<img src=x>"},
                     "host_start": {"monotonic_ms": 100}}],
        "events": [{"stage": "action", "action_index": 0, "t_ms": 120,
                    "screenshot": "screenshots/scene.png", "state": {"value": 1}}],
    }]
    (work / "runtime.json").write_text(json.dumps(runtime), encoding="utf-8")
    if hashed:
        hashes = {name: hashlib.sha256((work / name).read_bytes()).hexdigest()
                  for name in ("runtime.json", "videos/scene.webm", "screenshots/scene.png")}
        (work / "capture-completed.json").write_text(json.dumps({"files": hashes, "judge_calls": 0}))
    return runtime


def capture_report():
    return dict(report(), calls=[], all_recorded={"calls": 0})


def test_capture_only_page_groups_runtime_and_exposes_manual_local_media(tmp_path):
    for checkpoint in ("cp1", "cp2"):
        capture(tmp_path / checkpoint)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    data = capture_report()
    original = deepcopy(data)
    page = render_evaluation_record(data, tmp_path)
    parsed = ParsedHTML(page)
    assert "逐调用文件（0次）" in page
    assert "Checkpoint / 采集目录：cp1" in page and "Checkpoint / 采集目录：cp2" in page
    assert "场景 scene-1" in page and "criterion_id=T001" in page
    assert "action_index=0" in page and "t_ms=120" in page and "host_start" in page
    assert "&lt;script&gt;runtime goal&lt;/script&gt;" in page
    assert "&lt;img src=x&gt;" in page and "script" not in parsed.tags
    assert page.count("文件 SHA256 一致") == 6
    videos = [attrs for tag, attrs in parsed.elements if tag == "video"]
    images = [attrs for tag, attrs in parsed.elements if tag == "img"]
    assert len(videos) == len(images) == 2
    assert all(attrs.get("preload") == "none" and "controls" in attrs
               and "autoplay" not in attrs and "poster" not in attrs for attrs in videos)
    assert all(attrs.get("loading") == "lazy" for attrs in images)
    assert all(attrs["src"].startswith(tmp_path.as_uri() + "/") for attrs in videos + images)
    assert not any(tag == "details" and "open" in attrs for tag, attrs in parsed.elements)
    assert "img-src file:; media-src file:" in page
    assert "此页不重新执行动作" in page and "不代表视频播放位置" in page
    assert "不代表 judge 曾查看原视频或听取音频" in page
    assert data == original
    assert all(path.read_bytes() == content for path, content in before.items())


@pytest.mark.parametrize("changed,media_counts", [
    ("runtime.json", (0, 0)),
    ("videos/scene.webm", (0, 1)),
    ("screenshots/scene.png", (1, 0)),
])
def test_capture_hash_mismatch_disables_affected_embeds_but_preserves_records(
        tmp_path, changed, media_counts):
    work = tmp_path / "cp1"
    runtime = capture(work)
    if changed == "runtime.json":
        runtime[0]["goal"] = "changed goal"
        (work / changed).write_text(json.dumps(runtime))
    else:
        (work / changed).write_bytes(b"changed media")
    page = render_evaluation_record(capture_report(), tmp_path)
    parsed = ParsedHTML(page)
    assert "文件 SHA256 不匹配" in page
    assert "场景 scene-1" in page and "已记录动作" in page
    assert (parsed.tags.count("video"), parsed.tags.count("img")) == media_counts
    assert (work / changed).as_uri() in parsed.links


@pytest.mark.parametrize("digest", [None, "not-a-sha256"])
def test_invalid_media_hash_disables_embedding(tmp_path, digest):
    capture(tmp_path)
    path = tmp_path / "capture-completed.json"
    marker = json.loads(path.read_text())
    marker["files"]["videos/scene.webm"] = digest
    path.write_text(json.dumps(marker))
    page = render_evaluation_record(capture_report(), tmp_path)
    parsed = ParsedHTML(page)
    assert "哈希或哈希对象无效" in page
    assert "video" not in parsed.tags and "img" in parsed.tags


@pytest.mark.parametrize("content", [b"{bad json", b'{"files":[]}', b"\xff"])
def test_broken_capture_hash_manifest_is_visible_without_embedding(tmp_path, content):
    capture(tmp_path)
    (tmp_path / "capture-completed.json").write_bytes(content)
    page = render_evaluation_record(capture_report(), tmp_path)
    parsed = ParsedHTML(page)
    assert "采集哈希清单无法读取" in page and "场景 scene-1" in page
    assert "video" not in parsed.tags and "img" not in parsed.tags


@pytest.mark.parametrize("content,notice", [
    (b"{bad json", "runtime 无法读取"),
    (b"{}", "runtime.json 需要场景列表"),
    (b"\xff", "runtime 无法读取"),
    (b'[null, {"id":"broken", "events":[null]}, {"events":{}}]', "格式错误"),
])
def test_bad_runtime_does_not_hide_other_checkpoints(tmp_path, content, notice):
    capture(tmp_path / "cp1")
    broken = tmp_path / "cp2"
    broken.mkdir()
    (broken / "runtime.json").write_bytes(content)
    page = render_evaluation_record(capture_report(), tmp_path)
    parsed = ParsedHTML(page)
    assert notice in page and "Checkpoint / 采集目录：cp2" in page
    assert parsed.tags.count("video") == parsed.tags.count("img") == 1


def test_legacy_capture_without_video_keeps_actions_and_screenshots(tmp_path):
    runtime = capture(tmp_path, hashed=False)
    (tmp_path / "videos/scene.webm").unlink()
    runtime.append({"id": "not-recorded", "actions": [], "events": []})
    (tmp_path / "runtime.json").write_text(json.dumps(runtime))
    page = render_evaluation_record(capture_report(), tmp_path)
    parsed = ParsedHTML(page)
    assert "证据未找到" in page and "未记录录像" in page
    assert "未单独核验哈希" in page and "场景 not-recorded" in page
    assert "已记录动作" in page and "未记录截图事件" in page
    assert "video" not in parsed.tags and parsed.tags.count("img") == 1


@pytest.mark.parametrize("reference", ["traversal", "absolute", "symlink", "directory_symlink", "dot"])
def test_media_paths_stay_in_the_capture_media_directories(tmp_path, reference):
    root = tmp_path / "evidence"
    work = root / "cp1"
    runtime = capture(work, hashed=False)
    outside = tmp_path / "private"
    outside.mkdir()
    (outside / "video.webm").write_bytes(b"private video")
    (outside / "image.png").write_bytes(b"private image")
    if reference == "traversal":
        (root / "video.webm").write_bytes(b"another capture")
        (root / "image.png").write_bytes(b"another capture")
        video, image = "../video.webm", "../image.png"
    elif reference == "absolute":
        video, image = str(work / "videos/scene.webm"), str(work / "screenshots/scene.png")
    elif reference == "symlink":
        (work / "videos/escape.webm").symlink_to(outside / "video.webm")
        (work / "screenshots/escape.png").symlink_to(outside / "image.png")
        video, image = "videos/escape.webm", "screenshots/escape.png"
    elif reference == "directory_symlink":
        for folder, name in (("videos", "scene.webm"), ("screenshots", "scene.png")):
            (work / folder / name).unlink()
            (work / folder).rmdir()
            (work / folder).symlink_to(outside, target_is_directory=True)
        video, image = "videos/video.webm", "screenshots/image.png"
    else:
        video = image = "."
    runtime[0]["video"] = video
    runtime[0]["events"][0]["screenshot"] = image
    (work / "runtime.json").write_text(json.dumps(runtime))
    page = render_evaluation_record(capture_report(), root)
    parsed = ParsedHTML(page)
    assert "链接已禁用" in page
    assert "video" not in parsed.tags and "img" not in parsed.tags
    assert all(link.startswith(("#", root.as_uri() + "/")) for link in parsed.links)
    assert "private video" not in page and "private image" not in page


def test_symlinked_runtime_and_hash_manifest_cannot_read_outside_root(tmp_path):
    root = tmp_path / "evidence"
    capture(root / "cp1", hashed=False)
    secret = tmp_path / "private.json"
    secret.write_text('[{"id":"SECRET_CONTENT"}]')
    (root / "cp1/capture-completed.json").symlink_to(secret)
    (root / "cp2").mkdir()
    (root / "cp2/runtime.json").symlink_to(secret)
    page = render_evaluation_record(capture_report(), root)
    parsed = ParsedHTML(page)
    assert "路径越过证据根目录" in page
    assert "SECRET_CONTENT" not in page and secret.as_uri() not in parsed.links
    assert "video" not in parsed.tags and "img" not in parsed.tags


def test_static_page_escapes_all_untrusted_text_and_shows_sent_parameters(tmp_path):
    path = tmp_path / "answer.json"
    path.write_text('{"verdict":"PASS"}')
    reviews = review_index(manifest(sha256=hashlib.sha256(path.read_bytes()).hexdigest()), tmp_path)
    html = render_evaluation_record(report(), tmp_path, reviews=reviews)
    parsed = ParsedHTML(html)
    assert "script" not in parsed.tags and "img" not in parsed.tags
    assert "&lt;script&gt;" in html and "&lt;img src=x" in html
    assert "结构接受；不代表语义正确" in html
    assert "request_parameters" in html and "&quot;sent&quot;: true" in html
    assert "&quot;seed&quot;: 123" in html
    assert "未知 / 未记录" in html
    assert all(link.startswith(("file://", "#")) for link in parsed.links)


def test_game_owned_runtime_files_are_not_presented_as_host_captures(tmp_path):
    for directory in ("cp1/game", "cp1/source", "cp1/invocations/example"):
        path = tmp_path / directory / "runtime.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps([{"id": "not-a-host-capture", "events": []}]))
    html = render_evaluation_record(report(), tmp_path)
    assert "not-a-host-capture" not in html
    assert "所选目录内未找到 runtime.json" in html


def test_file_links_are_root_bound_and_missing_items_stay_visible(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    outside = tmp_path / "private.txt"
    outside.write_text("private")
    (root / "escape").symlink_to(outside)
    for path in ("../private.txt", str(outside), "escape", "javascript:alert(1)"):
        checked = inspect_evidence(root, path)
        assert checked["uri"] is None
        assert checked["status"] in {"outside_root", "missing"}
    safe = root / "原图 #1.txt"
    safe.write_text("safe")
    assert inspect_evidence(root, safe.name)["uri"] == safe.as_uri()
    reviews = review_index(manifest("missing.json", "0" * 64), root)
    assert len(reviews["experiments"][0]["entries"]) == 1
    assert reviews["file_status_counts"] == {"missing": 1}
    assert "证据未找到" in render_evaluation_record(report(), root, reviews=reviews)


def test_hash_object_is_explicit_and_mismatch_does_not_delete_the_review(tmp_path):
    path = tmp_path / "answer.json"
    path.write_text('{"verdict":"PASS"}')
    original = manifest(sha256="0" * 64)
    snapshot = deepcopy(original)
    reviews = review_index(original, tmp_path)
    assert original == snapshot
    row = reviews["experiments"][0]["entries"][0]
    assert row["original_verdict"] == "PASS"
    assert row["classification"] == "CONFIRMED_FALSE_PASS"
    assert row["evidence_checks"][0]["check"]["status"] == "hash_mismatch"
    assert "SHA256 不匹配" in render_evaluation_record(report(), tmp_path, reviews=reviews)
    checked = inspect_evidence(tmp_path, "answer.json", sha256="0" * 64, hash_object="parsed_json")
    assert checked["status"] == "invalid_hash"


def test_local_records_show_model_usage_and_duration_sources_without_provider_claim(tmp_path):
    data = report()
    data["calls"][0].update(
        integrity="record_verified", actual_model_source="external_agent_reported",
        usage_source="codex_turn_completed", usage_issues=["model usage unavailable"],
        duration_scope="cli_process_including_tools",
    )
    page = render_evaluation_record(data, tmp_path)
    assert "调用状态：completed" in page
    assert "provider：completed" not in page
    assert "external_agent_reported" in page and "codex_turn_completed" in page
    assert "model usage unavailable" in page and "cli_process_including_tools" in page
    assert "不等于 provider 身份回执" in page


def test_committed_index_separates_known_errors_and_policy_disagreements():
    path = Path(__file__).resolve().parents[1] / "docs/evaluation-protocol-quality/visual-review-index.json"
    data = json.loads(path.read_text())
    first, second = data["experiments"]
    assert len(first["entries"]) == 15 and len(second["entries"]) == 2
    counts = {}
    for experiment in data["experiments"]:
        for row in experiment["entries"]:
            counts[row["classification"]] = counts.get(row["classification"], 0) + 1
            assert row["original_verdict"] in {"PASS", "FAIL", "UNKNOWN"}
            for evidence in row["evidence"]:
                assert not Path(evidence["path"]).is_absolute()
                assert evidence["hash_object"] == "file_bytes"
                assert len(evidence["sha256"]) == 64
    assert counts == {"NON_DECISIVE_EXPLANATION_ERROR": 4,
                      "EVIDENCE_SUFFICIENCY_POLICY_AMBIGUITY": 9,
                      "CONFIRMED_FALSE_PASS": 3,
                      "MISSED_RENDERED_COUNTEREXAMPLE_UNKNOWN": 1}


def test_cli_keeps_json_only_usage_and_adds_optional_html_and_review_root(tmp_path, monkeypatch):
    root = tmp_path / "calls"
    root.mkdir()
    evidence = tmp_path / "external-evidence"
    evidence.mkdir()
    original = evidence / "answer.json"
    original.write_text('{"verdict":"PASS"}')
    saved = original.read_bytes()
    review_file = tmp_path / "reviews.json"
    review_file.write_text(json.dumps(manifest(sha256=hashlib.sha256(saved).hexdigest())))
    monkeypatch.setattr(cli, "summarize_evaluation", lambda *a, **k: report())
    output = tmp_path / "legacy.json"
    monkeypatch.setattr(sys, "argv", ["report", str(root), "--output", str(output)])
    cli.main()
    assert "reviews" not in json.loads(output.read_text())
    output, page = tmp_path / "new.json", tmp_path / "new.html"
    monkeypatch.setattr(sys, "argv", ["report", str(root), "--output", str(output), "--html", str(page),
                                    "--reviews", str(review_file), "--evidence-root", str(evidence)])
    cli.main()
    assert json.loads(output.read_text())["reviews"]["file_status_counts"] == {"verified": 1}
    assert original.as_uri() in ParsedHTML(page.read_text()).links
    assert original.read_bytes() == saved


@pytest.mark.parametrize("same_path", [False, True])
def test_cli_rejects_conflicting_outputs_before_writing_json(tmp_path, monkeypatch, same_path):
    output = tmp_path / "output.json"
    page = output if same_path else tmp_path / "existing.html"
    if not same_path:
        page.write_text("keep")
    monkeypatch.setattr(sys, "argv", ["report", str(tmp_path), "--output", str(output), "--html", str(page)])
    with pytest.raises(SystemExit):
        cli.main()
    assert not output.exists()
    if not same_path:
        assert page.read_text() == "keep"
