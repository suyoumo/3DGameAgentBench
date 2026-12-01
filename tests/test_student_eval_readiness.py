"""Tests for SQLite WAL config, router multi-judge allowlist, drift-warn resume, and student eval tooling."""
from __future__ import annotations

import asyncio
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app import database
from app.routers import folder_eval_router
from app.services.scene_harness import HARDBENCH_V5_XHIGH_JUDGE_HARNESS
from scripts import prepare_final_only_shards
from scripts import run_folder_trajectory as runner
from scripts import run_student_eval as student_eval
from scripts import student_slices
from test_folder_eval import built, client, frozen_payload
from test_folder_trajectory_runner import checkpoint_manifest


def test_sqlite_wal_and_busy_timeout_configured(tmp_path):
    db_file = tmp_path / "wal_check.db"

    async def scenario():
        eng = create_async_engine(f"sqlite+aiosqlite:///{db_file}", connect_args={"timeout": 30})
        from sqlalchemy import event
        event.listen(eng.sync_engine, "connect", database._configure_sqlite_connection)
        try:
            async with eng.connect() as conn:
                mode = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
                busy = (await conn.execute(text("PRAGMA busy_timeout"))).scalar_one()
                assert str(mode).lower() == "wal"
                assert int(busy) == 30000
        finally:
            await eng.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("harness", [
    "codex+gpt-6.1-terra@xhigh",
    "deepseek-api+MiniMax-M3.1-Flash",
    "deepseek-api+GLM-5.3-Flash",
    "deepseek-api+k3.1-pro-highspeed",
])
def test_folder_eval_router_accepts_codex_and_vetted_external_api_judges(client, built, monkeypatch, harness):
    api, _, _ = client
    from unittest.mock import AsyncMock
    monkeypatch.setattr(folder_eval_router, "_rejudge_in_background", AsyncMock())
    body = {**frozen_payload(built), "judge_harness": harness, "progress_harness": harness}
    resp = api.post("/api/folder-eval", json=body)
    assert resp.status_code == 200, resp.text
    saved = api.get(f"/api/eval/{resp.json()['id']}").json()
    assert saved["judge_harness"] == harness
    assert saved["progress_harness"] == harness


def test_folder_eval_router_still_rejects_unvetted_external_api_judge(client, built):
    api, _, _ = client
    body = {
        **frozen_payload(built),
        "judge_harness": "deepseek-api+totally-unknown-model",
        "progress_harness": "deepseek-api+totally-unknown-model",
    }
    resp = api.post("/api/folder-eval", json=body)
    assert resp.status_code == 400


def test_resume_evaluator_drift_warns_instead_of_failing_when_opt_in(tmp_path, monkeypatch, capsys):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    old = {**data, "evaluator_sha256": "0" * 64}

    monkeypatch.delenv("ARENA_EVALUATOR_DRIFT", raising=False)
    with pytest.raises(ValueError, match="evaluator_sha256"):
        runner.check_resume(old, data, accept_evaluation_code_change=True)

    monkeypatch.setenv("ARENA_EVALUATOR_DRIFT", "warn")
    assert runner.check_resume(old, data, accept_evaluation_code_change=True) is None
    assert "evaluator_sha256 drift" in capsys.readouterr().err


def test_attest_arena_evaluator_warns_on_drift_when_opt_in(monkeypatch, capsys):
    actual = "a" * 64
    expected = "b" * 64

    def handler(_request):
        return httpx.Response(200, json={"evaluator_sha256": actual})

    async def call():
        async with httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(handler)) as c:
            return await runner.attest_arena_evaluator(c, expected)

    monkeypatch.delenv("ARENA_EVALUATOR_DRIFT", raising=False)
    with pytest.raises(runner.EvaluatorMismatch):
        asyncio.run(call())

    monkeypatch.setenv("ARENA_EVALUATOR_DRIFT", "warn")
    assert asyncio.run(call()) == actual
    assert "Arena evaluator drift" in capsys.readouterr().err


def test_prepare_final_only_shards_defaults_to_formal_codex_terra():
    import inspect
    sig = inspect.signature(prepare_final_only_shards.prepare)
    assert sig.parameters["harness"].default == HARDBENCH_V5_XHIGH_JUDGE_HARNESS


def test_student_eval_validates_harnesses_and_env(monkeypatch):
    # Formal Codex terra requires `codex` on PATH
    monkeypatch.setattr(student_eval.shutil, "which", lambda _name, path=None: "/usr/local/bin/codex")
    student_eval.validate_harness_and_env(HARDBENCH_V5_XHIGH_JUDGE_HARNESS, {"PATH": "/usr/local/bin"})

    monkeypatch.setattr(student_eval.shutil, "which", lambda _name, path=None: None)
    with pytest.raises(SystemExit, match="codex"):
        student_eval.validate_harness_and_env(HARDBENCH_V5_XHIGH_JUDGE_HARNESS, {"PATH": ""})

    # External API judges remain supported with JUDGE_BASE_URL
    student_eval.validate_harness_and_env(
        "deepseek-api+MiniMax-M3.1-Flash",
        {"JUDGE_BASE_URL": "https://api.minimax.cn/anthropic"},
    )
    with pytest.raises(SystemExit, match="JUDGE_BASE_URL"):
        student_eval.validate_harness_and_env("deepseek-api+MiniMax-M3.1-Flash", {})

    with pytest.raises(SystemExit, match="Unsupported judge harness"):
        student_eval.validate_harness_and_env("deepseek-api+not-vetted", {"JUDGE_BASE_URL": "https://x"})


def test_student_slices_split_pack_and_merge_roundtrip(tmp_path):
    spec_root = tmp_path / "specs"
    for tid in ["T001", "T002", "T003"]:
        shard = spec_root / tid / "gpt6-astra" / "parent_shards" / "parent_shard_H01"
        (shard / "prepared").mkdir(parents=True)
        (shard / "prepared" / "trajectory.json").write_text("{}", encoding="utf-8")
        rep = shard / "report_codex_terra"
        rep.mkdir(parents=True)
        (rep / "parent_shard_H01_codex_terra.json").write_text(
            json.dumps({
                "evaluator_sha256": "e" * 64,
                "judge_harness": HARDBENCH_V5_XHIGH_JUDGE_HARNESS,
                "rounds": [{"task_status": "completed" if tid != "T003" else "unmeasurable"}],
            }),
            encoding="utf-8",
        )

    slices_dir = tmp_path / "slices"
    slices = student_slices.write_slices(spec_root, size=2, out_dir=slices_dir)
    assert [s["tasks"] for s in slices] == [["T001", "T002"], ["T003"]]

    # Pack each slice as a student handback tarball
    arc1 = tmp_path / "handback_s1.tar.gz"
    arc2 = tmp_path / "handback_s2.tar.gz"
    student_eval.package_handback(spec_root, ["T001", "T002"], "codex_terra", arc1)
    student_eval.package_handback(spec_root, ["T003"], "codex_terra", arc2)

    merged_root = tmp_path / "merged_specs"
    summary = student_slices.merge_handbacks(merged_root, [arc1, arc2])
    assert summary["consistent_evaluator"] is True
    assert summary["consistent_harness"] is True
    assert summary["conflicts"] == []
    assert summary["status_counts"] == {"completed": 2, "unmeasurable": 1}
    assert summary["unmeasurable_rate"] == round(1 / 3, 4)


def test_reused_arena_identity_mismatch_is_recorded_not_fatal(tmp_path, monkeypatch):
    """`--api` attaches to a server this script did not start, so mismatch must not abort."""
    from scripts import run_student_eval as student

    identity = {"evaluator_sha256": "b" * 64}
    record = student.note_reused_arena_identity("http://127.0.0.1:9999", identity, tmp_path)

    assert record["reused_server"] is True
    assert record["attested_evaluator_sha256"] == "b" * 64
    # The local value is whatever this checkout hashes to; the comparison is recorded either way
    # and never raises, which is the whole point of a non-blocking check.
    assert record["matches_local_checkout"] in (True, False, None)
    if record["matches_local_checkout"] is False:
        assert "different evaluator" in record["warning"]
    written = json.loads((tmp_path / "outputs" / "reused_arena_identity.json").read_text())
    assert written["api"] == "http://127.0.0.1:9999"
    assert written["reused_server"] is True


def test_reused_arena_identity_records_a_match_without_warning(tmp_path, monkeypatch):
    from scripts import run_student_eval as student

    monkeypatch.setattr(student, "note_reused_arena_identity", student.note_reused_arena_identity)
    from app.services import trajectory_evaluator
    monkeypatch.setattr(trajectory_evaluator, "evaluator_sha256", lambda: "c" * 64)
    record = student.note_reused_arena_identity("http://x:1", {"evaluator_sha256": "c" * 64}, tmp_path)
    assert record["matches_local_checkout"] is True
    assert "warning" not in record
