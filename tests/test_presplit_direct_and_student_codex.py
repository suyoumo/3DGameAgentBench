"""Tests for P3 (presplit direct visual routing) and P4 (student Codex runner usability)."""
from __future__ import annotations

import json
from pathlib import Path

from app.services.lean_assertion import presplit
from app.services.scene_harness import HARDBENCH_V5_XHIGH_JUDGE_HARNESS, Plan
from scripts import run_student_eval


def _spec_with_evidence(evidence_list):
    return {
        "schema_version": 5,
        "assurance_mode": "advisory_audit",
        "detailed_rubrics": {
            "rubrics": [
                {
                    "criterion_id": "C1",
                    "original_text": "Title banner is visible",
                    "unresolved": [],
                    "atoms": [
                        {
                            "id": f"C1.a{idx}",
                            "dimension": "VISUAL",
                            "category": "UI",
                            "role": "CORE",
                            "contract": {
                                "expected": "visible",
                                "evidence": ev,
                                "cases": [{"id": "default", "text": "check banner"}],
                            },
                        }
                        for idx, ev in enumerate(evidence_list, 1)
                    ],
                }
            ]
        },
    }


def test_presplit_direct_visual_plan_only_triggers_when_all_atoms_are_pure_visual():
    pure_spec = _spec_with_evidence([[{"kind": "image"}], [{"kind": "hud"}]])
    assert presplit.is_all_pure_visual(pure_spec) is True
    raw_plan = presplit.presplit_direct_visual_plan(pure_spec)
    assert raw_plan is not None
    plan = Plan.model_validate(raw_plan)
    assert plan.scenarios == []
    assert [(u.atom_id, u.case_id, u.cause) for u in plan.unplannable] == [
        ("C1.a1", "case-1", "infeasible"),
        ("C1.a2", "case-1", "infeasible"),
    ]

    mixed_spec = _spec_with_evidence([[{"kind": "image"}], [{"kind": "state"}]])
    assert presplit.is_all_pure_visual(mixed_spec) is False
    assert presplit.presplit_direct_visual_plan(mixed_spec) is None


def test_student_eval_defaults_to_formal_terra_xhigh_and_enables_new_switches(tmp_path, monkeypatch):
    assert run_student_eval.DEFAULT_HARNESS == HARDBENCH_V5_XHIGH_JUDGE_HARNESS
    assert run_student_eval.DEFAULT_HARNESS == "codex+gpt-6.1-terra@xhigh"

    monkeypatch.setattr(run_student_eval, "_user_codex_has_custom_provider", lambda home=None: True)
    env = run_student_eval.build_runtime_env(
        {"PATH": "/usr/bin"},
        runtime_dir=tmp_path / "rt",
        server_port=8424,
        preview_port=8415,
        allow_drift=False,
    )
    assert env["ARENA_LEAN_ROUTE_RECOVERY"] == "true"
    assert env["ARENA_LEAN_VISUAL_AGENT"] == "true"
    assert env["ARENA_LEAN_RECOVER_BLOCKED_ADAPTER"] == "true"
    assert env["ARENA_LEAN_VISUAL_ARBITRATION_REPEATS"] == "1"
    assert env["ARENA_LEAN_PRESPLIT_DIRECT_VISUAL"] == "true"
    assert env["ARENA_PARALLEL_INDEPENDENT_JUDGMENTS"] == "true"
    assert env["ARENA_CODEX_USE_USER_CONFIG"] == "true"

    # Explicit caller override is respected.
    env_override = run_student_eval.build_runtime_env(
        {"PATH": "/usr/bin", "ARENA_CODEX_BASE_URL": "https://example.invalid/v1"},
        runtime_dir=tmp_path / "rt",
        server_port=8424,
        preview_port=8415,
        allow_drift=False,
    )
    assert "ARENA_CODEX_USE_USER_CONFIG" not in env_override


def test_user_codex_custom_provider_detection(tmp_path):
    assert run_student_eval._user_codex_has_custom_provider(tmp_path) is False
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    (codex_dir / "config.toml").write_text(
        'model_provider = "custom"\n[model_providers.custom]\nbase_url = "https://proxy.example/v1"\n',
        encoding="utf-8",
    )
    assert run_student_eval._user_codex_has_custom_provider(tmp_path) is True


def test_probe_codex_connectivity_builds_expected_command(monkeypatch):
    seen = {}

    class DummyProc:
        returncode = 0
        stdout = "OK\n"
        stderr = ""

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return DummyProc()

    monkeypatch.setattr("shutil.which", lambda name, path=None: "/opt/homebrew/bin/codex")
    monkeypatch.setattr("subprocess.run", fake_run)

    ok, msg = run_student_eval.probe_codex_connectivity(
        "codex+gpt-6.1-terra@xhigh",
        {"PATH": "/opt/homebrew/bin", "ARENA_CODEX_USE_USER_CONFIG": "true"},
    )
    assert ok is True
    assert "gpt-6.1-terra" in msg and "xhigh" in msg
    assert "--ignore-user-config" not in seen["cmd"]
    assert "-m" in seen["cmd"] and "gpt-6.1-terra" in seen["cmd"]
    assert 'model_reasoning_effort="xhigh"' in seen["cmd"]
