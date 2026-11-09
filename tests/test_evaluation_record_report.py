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
        self.tags, self.links = [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == "a":
            self.links.append(dict(attrs)["href"])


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
