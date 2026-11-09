"""Original line references avoid model transcription without changing evidence."""
import asyncio
import base64
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.services.atomic_scene import _runtime_refs, aggregate_atomic
from app.services.evidence_contract import validate_evidence_contract
from app.services.scene_harness import InvalidAttempt, Plan, invoke_json
from test_atomic_source_evidence import evaluate, fixtures, joint_case, source_case
from test_evidence_contract import attach, result


def line_case(tmp_path, content=b"// original\nconst value = 1; // keep comment\n"):
    spec, raw = source_case(tmp_path)
    path = tmp_path / "source/index.html"
    path.write_bytes(content)
    ref = {"kind": "source", "path": "index.html",
           "sha256": hashlib.sha256(content).hexdigest(), "line_start": 1, "line_end": 2}
    raw["scenarios"][0]["checks"][0]["evidence_refs"] = [ref]
    return spec, raw, ref


@pytest.mark.parametrize("content", [
    b"// original\nconst value = 1; // keep comment\n",
    b"// original\r\nconst value = 1; // keep comment\r\n",
    "// 原文\nconst value = 1; // 保留注释".encode(),
])
def test_lines_resolve_original_text_without_mutating_provider_reference(tmp_path, content):
    spec, raw, ref = line_case(tmp_path, content)
    before = deepcopy(raw)
    resolved = _runtime_refs([ref], {}, tmp_path)
    assert resolved == [(ref, {"stage": "source",
                              "source_quote": (tmp_path / "source/index.html").read_text()})]
    row = evaluate(spec, raw, tmp_path)[0]
    published = row["diagnostics"][0]["evidence_refs"][0]
    assert {k: v for k, v in published.items() if k != "scenario_id"} == ref
    assert "quote" not in published and raw == before


@pytest.mark.parametrize("start,end", [
    (0, 1), (-1, 1), (2, 1), (1, 3), (True, 2), (1, False),
    (1.0, 2), (1, 2.0), ("1", 2), (1, "2"),
])
def test_bad_line_numbers_are_rejected_at_the_exact_reference(tmp_path, start, end):
    spec, raw, ref = line_case(tmp_path)
    ref.update(line_start=start, line_end=end)
    with pytest.raises(InvalidAttempt, match=r"evidence_refs\[0\].*line range"):
        evaluate(spec, raw, tmp_path)


@pytest.mark.parametrize("change", [
    {"quote": "// original"}, {"line_end": None}, {"extra": 1},
])
def test_line_shape_cannot_mix_quote_or_extra_fields(tmp_path, change):
    _, _, ref = line_case(tmp_path)
    ref.update(change)
    with pytest.raises(InvalidAttempt):
        _runtime_refs([ref], {}, tmp_path)
    if "line_end" in change:
        ref.pop("line_end")
        with pytest.raises(InvalidAttempt):
            _runtime_refs([ref], {}, tmp_path)


@pytest.mark.parametrize("defect", ["hash", "changed", "outside", "absolute", "generated", "omitted", "duplicate"])
def test_lines_keep_original_hash_and_supplied_file_boundary(tmp_path, defect):
    _, _, ref = line_case(tmp_path)
    original = tmp_path / "source/index.html"
    if defect == "hash":
        ref["sha256"] = "0" * 64
    elif defect == "changed":
        original.write_bytes(original.read_bytes() + b"// changed")
    elif defect == "outside":
        ref["path"] = "../outside.html"
    elif defect == "absolute":
        ref["path"] = str(original)
    elif defect == "generated":
        (tmp_path / "game").mkdir()
        (tmp_path / "game/index.html").write_bytes(original.read_bytes())
        ref["path"] = "../game/index.html"
    elif defect == "omitted":
        (tmp_path / "source/unused.html").write_bytes(original.read_bytes())
        ref["path"] = "unused.html"
    else:
        for name in ["a.js", "b.js"]:
            (tmp_path / "source" / name).write_bytes(original.read_bytes())
        ref["path"] = "b.js"
    with pytest.raises(InvalidAttempt, match="sha256 differs|path was not supplied"):
        _runtime_refs([ref], {}, tmp_path)


@pytest.mark.parametrize("projection", ["single_payload", "multiline_payload", "verified_engine"])
def test_projected_files_cannot_claim_original_line_ranges(tmp_path, monkeypatch, projection):
    import app.services.scene_harness as harness
    if projection == "verified_engine":
        engine = "// known engine\nconst engine = 1;"
        monkeypatch.setattr(harness, "_THREE_R147_SHA256", hashlib.sha256(engine.encode()).hexdigest())
        text = "/* three.js r147 (MIT) */\n" + engine + "\n/* THREE.GLTFLoader r147 (MIT) */\nconst game = 2;"
    else:
        payload = base64.b64encode(b"asset" * 1000).decode()
        if projection == "multiline_payload":
            payload = "\n".join(payload[i:i + 76] for i in range(0, len(payload), 76))
        text = '// visible\nconst data = "data:application/octet-stream;base64,' + payload + '";'
    _, _, ref = line_case(tmp_path, text.encode())
    with pytest.raises(InvalidAttempt, match="projected"):
        _runtime_refs([ref], {}, tmp_path)


@pytest.mark.parametrize("quote", [
    "const value = 1;",  # An exact short excerpt remains valid.
    "const value = 1; }",
    "const value = 1;\n",  # The actual line includes a comment.
    "// originalconst value = 1;",  # Separate fragments cannot be joined.
])
def test_legacy_quotes_still_require_exact_contiguous_text(tmp_path, quote):
    _, _, ref = line_case(tmp_path)
    ref.pop("line_start")
    ref.pop("line_end")
    ref["quote"] = quote
    before = deepcopy(ref)
    if quote == "const value = 1;":
        assert _runtime_refs([ref], {}, tmp_path)[0][1]["source_quote"] == quote
    else:
        with pytest.raises(InvalidAttempt, match="exact contiguous excerpt"):
            _runtime_refs([ref], {}, tmp_path)
    assert ref == before


def test_temporal_pass_with_lines_still_requires_structured_temporal_evidence(tmp_path):
    spec, raw, runtime = joint_case(tmp_path)
    check = raw["scenarios"][0]["checks"][0]
    source = check["evidence_refs"][0]
    source.pop("quote")
    source.update(line_start=1, line_end=1)
    plan = Plan.model_validate(fixtures["candidate"](spec))
    assert aggregate_atomic(plan, raw, fixtures["criteria"](spec), spec, runtime, tmp_path)[0]["passed"]
    check.pop("temporal_evidence")
    with pytest.raises(InvalidAttempt, match="Temporal PASS needs temporal_evidence"):
        aggregate_atomic(plan, raw, fixtures["criteria"](spec), spec, runtime, tmp_path)


def test_lines_do_not_replace_frozen_pending_timing_quote_references():
    from test_action_response_binding import fixture, gap
    values = fixture(later=((550, 552, "pending", 2), (700, 702, "pending", 3)), pending=True)
    assert gap(values, "FAIL") is None
    ref, resolved = values[2][-1]
    original_quote = ref.pop("quote")
    ref.update(line_start=1, line_end=1)
    assert resolved["source_quote"] == original_quote
    assert "every frozen exact source" in gap(values, "FAIL")


def test_published_contract_accepts_lines_without_fabricating_a_quote(tmp_path):
    row = result()
    ref = {"kind": "source", "path": "index.html", "sha256": "a" * 64,
           "line_start": 2, "line_end": 5, "scenario_id": "scene"}
    row["diagnostics"][0].update(evidence_refs=[ref], contract={"evidence": [{"kind": "source"}]})
    contract, _ = attach(tmp_path, row)
    validate_evidence_contract(contract)
    assert contract["evidence_refs"] == [ref] and "quote" not in ref
    for change in [{"line_start": True}, {"line_start": 0}, {"line_end": 1},
                   {"line_end": "5"}, {"quote": "mixed"}, {"extra": 1}]:
        bad = deepcopy(contract)
        bad["evidence_refs"][0].update(change)
        with pytest.raises(ValueError):
            validate_evidence_contract(bad)


@pytest.mark.parametrize("name,scoped", [
    ("judgment", False), ("judgment-001", True), ("review", False), ("candidate", False),
])
def test_only_judge_numbers_unprojected_source_and_keeps_original_hash(tmp_path, monkeypatch, name, scoped):
    (tmp_path / "source").mkdir()
    original = b"<script src='asset.js'></script>\r\n<!-- original comment -->"
    (tmp_path / "source/index.html").write_bytes(original)
    payload = base64.b64encode(b"asset" * 1000).decode()
    (tmp_path / "source/asset.js").write_text('const data = "data:application/octet-stream;base64,' + payload + '";')
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))
    (tmp_path / "runtime.json").write_text(json.dumps([{"id": "s", "events": []}]))

    async def launch(*args, **kwargs):
        output = Path(args[args.index("--output-last-message") + 1])
        class Process:
            pid, returncode = 1234, 0

            async def communicate(self, payload):
                prompt = payload.decode()
                material = json.loads(prompt[prompt.index('{"request.json":'):])
                is_judge = name == "judgment" or scoped
                assert ("source_line_references" in material) == is_judge
                if is_judge:
                    assert material["source_files"]["index.html"] == "1|<script src='asset.js'></script>\n2|<!-- original comment -->"
                    assert material["source_line_references"]["line_counts"] == {"index.html": 2}
                else:
                    assert material["source_files"]["index.html"] == original.decode().replace("\r\n", "\n")
                assert material["source_files"]["asset.js"].startswith('const data = "data:')
                assert "PAYLOAD_OMITTED_SHA256" in material["source_files"]["asset.js"]
                assert material["source_file_sha256"]["index.html"] == hashlib.sha256(original).hexdigest()
                output.write_text(json.dumps({"valid": True, "scenarios": [{"id": "s"}]}))
                return b"", b""
        return Process()

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    asyncio.run(invoke_json(tmp_path, "Judge", name, "codex+gpt-6-astra", 60,
                            scenario_ids=["s"] if scoped else None))
    assert (tmp_path / "source/index.html").read_bytes() == original


def test_numbering_overhead_is_checked_before_any_model_call(tmp_path, monkeypatch):
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("x\n" * 10_000)
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html", "context": "x" * 900_000}))
    (tmp_path / "runtime.json").write_text(json.dumps([{"id": "s", "events": []}]))

    async def unexpected(*args, **kwargs):
        pytest.fail("Numbering overhead must be included before starting a model call")

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", unexpected)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    with pytest.raises(InvalidAttempt, match="before judgment"):
        asyncio.run(invoke_json(tmp_path, "Judge", "judgment", "codex+gpt-6-astra", 60))
    capacity = json.loads((tmp_path / "judgment-capacity.json").read_text())
    assert capacity["batches"][0]["prompt_chars"] > capacity["limit"]
