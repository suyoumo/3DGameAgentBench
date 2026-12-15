from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import urllib.error

from fastapi.testclient import TestClient
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_DIR = REPO_ROOT / "scripts" / "hardbench_release"
MONITOR_DIR = RELEASE_DIR / "eval_monitor"
for _p in (str(REPO_ROOT), str(RELEASE_DIR), str(MONITOR_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import run_multi_models_4ch_v31 as R  # noqa: E402
import run_managed_eval_v31 as ME  # noqa: E402
import server as MON  # noqa: E402


def test_cap_stage1_chromium_concurrency() -> None:
    raw = [
        ("CH1", 15, 0.0, 7, 1),
        ("CH2", 15, 0.0, 7, 1),
        ("CH3", 15, 0.0, 7, 1),
    ]
    capped = R.cap_stage1_chromium_concurrency(raw, max_chromium=6)
    assert sum(c[3] * c[4] for c in capped) == 6
    assert all(c[4] == 1 for c in capped)

    already_safe = [("CH1", 15, 0.0, 2, 1), ("CH2", 15, 0.0, 2, 1)]
    assert R.cap_stage1_chromium_concurrency(already_safe, max_chromium=6) == already_safe


def test_preflight_filter_channels(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeResp:
        status = 200

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> bool:
            return False

    def _fake_urlopen(req, timeout=12.0):
        auth = req.get_header("Authorization") or ""
        if "key402" in auth:
            raise urllib.error.HTTPError(req.full_url, 402, "quota", {}, io.BytesIO(b"quota_exceeded"))
        if "key404" in auth:
            raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO(b"model_invalid"))
        if "key500" in auth:
            raise urllib.error.HTTPError(req.full_url, 500, "server err", {}, io.BytesIO(b"transient"))
        return _FakeResp()

    monkeypatch.setattr(R.urllib.request, "urlopen", _fake_urlopen)
    env = {
        "CH1_BASE_URL": "https://api.example.com/v1",
        "CH1_API_KEY": "key200",
        "CH1_MODEL": "step-5",
        "CH2_BASE_URL": "https://api.example.com/v1",
        "CH2_API_KEY": "key402",
        "CH2_MODEL": "step-5",
        "CH3_BASE_URL": "https://api.example.com/v1",
        "CH3_API_KEY": "key404",
        "CH3_MODEL": "step-5",
        "CH4_BASE_URL": "https://api.example.com/v1",
        "CH4_API_KEY": "key500",
        "CH4_MODEL": "step-5",
    }
    cfgs = [
        ("CH1", 15, 0.0, 8),
        ("CH2", 15, 0.0, 8),
        ("CH3", 15, 0.0, 8),
        ("CH4", 5, 42.0, 2),
    ]
    healthy = R.preflight_filter_channels(env, cfgs)
    assert [c[0] for c in healthy] == ["CH1", "CH4"]

    with pytest.raises(RuntimeError, match="All configured API channels failed"):
        R.preflight_filter_channels(env, [("CH2", 15, 0.0, 8), ("CH3", 15, 0.0, 8)])


def test_find_poisoned_scenarios(tmp_path: Path) -> None:
    tdir = tmp_path / "T003"
    sc = tdir / "scenarios"
    (sc / "ok_sc").mkdir(parents=True)
    (sc / "ok_sc" / "evidence_pack.json").write_text(
        json.dumps({"shots": [{"file": "01.png"}], "errors": []}), encoding="utf-8"
    )
    (sc / "zero_sc").mkdir(parents=True)
    (sc / "zero_sc" / "evidence_pack.json").write_text(
        json.dumps({"shots": [], "errors": []}), encoding="utf-8"
    )
    (sc / "timeout_sc").mkdir(parents=True)
    (sc / "timeout_sc" / "evidence_pack.json").write_text(
        json.dumps({"shots": [{"file": "01.png"}], "errors": ["scenario wall cap (180s) hit at step 2"]}),
        encoding="utf-8",
    )

    bad = sorted(p.name for p in R._find_poisoned_scenarios(tdir))
    assert bad == ["timeout_sc", "zero_sc"]


def test_scenarios_planned_without_screenshots_are_not_retried(tmp_path: Path) -> None:
    tdir = tmp_path / "T111"
    plan = {"scenarios": [
        {"id": "telemetry", "steps": [{"op": "inspect"}, {"op": "sample_60hz", "frames": 60}]},
        {"id": "telemetry_crashed", "steps": [{"op": "inspect"}, {"op": "step", "frames": 5}]},
        {"id": "shot_planned", "steps": [{"op": "inspect"}, {"op": "Screenshot"}]},
        {"id": "burst_on_hit", "steps": [{"op": "step_until", "expr": "1", "burst_on_hit": True}]},
    ]}
    tdir.mkdir()
    (tdir / "cartographer_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    packs = {
        "telemetry": {"shots": [], "errors": []},
        "telemetry_crashed": {"shots": [], "errors": ["scenario_exception: boom"]},
        "shot_planned": {"shots": [], "errors": []},
        "burst_on_hit": {"shots": [], "errors": []},
        "telemetry_r2": {"shots": [], "errors": []},  # repair variant: not in the plan, old rule
    }
    for sid, pk in packs.items():
        (tdir / "scenarios" / sid).mkdir(parents=True)
        (tdir / "scenarios" / sid / "evidence_pack.json").write_text(
            json.dumps({"scenario_id": sid, **pk}), encoding="utf-8")

    assert R.shotless_by_design(tdir) == {"telemetry", "telemetry_crashed"}
    bad = sorted(p.name for p in R._find_poisoned_scenarios(tdir))
    assert bad == ["burst_on_hit", "shot_planned", "telemetry_crashed", "telemetry_r2"]
    # No plan file: every 0-shot scenario stays poisoned (unchanged behaviour).
    (tdir / "cartographer_plan.json").unlink()
    assert len(R._find_poisoned_scenarios(tdir)) == 5


def test_planner_script_errors_do_not_poison_a_shotless_scenario(tmp_path: Path) -> None:
    # A planner step script that throws fails the same way on every re-run; only infrastructure
    # errors (crash, click timeout, wall cap) can be transient and justify healing.
    tdir = tmp_path / "T111"
    ids = ["steer_err", "until_rejected", "inspect_err", "click_timeout", "wall_cap"]
    plan = {"scenarios": [{"id": sid, "steps": [{"op": "inspect"}, {"op": "steer", "label": "x"}]} for sid in ids]}
    tdir.mkdir()
    (tdir / "cartographer_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    errors = {
        "steer_err": ["steer(approach_victim): TypeError: Cannot read properties of undefined (reading 'find')"],
        "until_rejected": ["step_until(rope) rejected: step_until expr cannot reference 'parent' (use only read-only S)"],
        "inspect_err": ["inspect(ready_baseline): TypeError: (a || []).slice is not a function", "inspect_rejected: bad"],
        "click_timeout": ["click(#start): Locator.click: Timeout 3000ms exceeded."],
        "wall_cap": ["scenario wall cap (180s) hit at step 4"],
    }
    for sid in ids:
        (tdir / "scenarios" / sid).mkdir(parents=True)
        (tdir / "scenarios" / sid / "evidence_pack.json").write_text(
            json.dumps({"scenario_id": sid, "shots": [], "errors": errors[sid]}), encoding="utf-8")

    assert R.transient_errors({"errors": errors["steer_err"] + errors["until_rejected"] + errors["inspect_err"]}) == []
    assert R.transient_errors({"errors": errors["click_timeout"]}) == errors["click_timeout"]
    bad = sorted(p.name for p in R._find_poisoned_scenarios(tdir))
    assert bad == ["click_timeout", "wall_cap"]


def test_repaired_scenarios_without_screenshot_steps_are_not_poisoned(tmp_path: Path) -> None:
    # TRAJ-REPAIR (`_r2`) and EV-REPAIR (`_evrep`) scenarios are not in cartographer_plan.json; their
    # recorded steps decide whether 0 shots was the plan or a failure.
    tdir = tmp_path / "T089"
    tdir.mkdir()
    plan = {"scenarios": [{"id": "B4_S_retry", "steps": [{"op": "inspect"}, {"op": "keys"}]},
                          {"id": "B1_S_hud", "steps": [{"op": "screenshot"}]}]}
    (tdir / "cartographer_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    packs = {
        "B4_S_retry": {"events": [{"op": "inspect"}, {"op": "keys"}], "shots": [], "errors": []},
        "B4_S_retry_r2": {"events": [{"op": "inspect"}, {"op": "step_until"}, {"op": "keys"}], "shots": [],
                          "errors": ["step_until(wait) rejected: step_until expr cannot reference 'prototype' (use only read-only S)"]},
        "B1_S_hud_evrep": {"events": [{"op": "inspect"}, {"op": "screenshot", "label": "hud"}], "shots": [], "errors": []},
        "B2_S_crash_r2": {"events": [], "shots": [], "errors": []},
        "B3_S_skip_r2": {"events": [{"op": "screenshot_skipped"}], "shots": [], "errors": []},
    }
    for sid, pack in packs.items():
        (tdir / "scenarios" / sid).mkdir(parents=True)
        (tdir / "scenarios" / sid / "evidence_pack.json").write_text(
            json.dumps({"scenario_id": sid, **pack}), encoding="utf-8")

    assert R.shotless_by_design(tdir) == {"B4_S_retry", "B4_S_retry_r2"}
    bad = sorted(p.name for p in R._find_poisoned_scenarios(tdir))
    assert bad == ["B1_S_hud_evrep", "B2_S_crash_r2", "B3_S_skip_r2"]


def test_managed_heal_skips_scenarios_planned_without_screenshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out_12m = tmp_path / "out"
    t_s1 = out_12m / "m" / "stage1_route_a_v5" / "m" / "T111"
    (t_s1 / "scenarios" / "telemetry").mkdir(parents=True)
    (t_s1 / "cartographer_plan.json").write_text(
        json.dumps({"scenarios": [{"id": "telemetry", "steps": [{"op": "inspect"}]}]}), encoding="utf-8")
    (t_s1 / "scenarios" / "telemetry" / "evidence_pack.json").write_text(
        json.dumps({"scenario_id": "telemetry", "shots": [], "errors": []}), encoding="utf-8")
    (t_s1 / "summary.json").write_text("{}", encoding="utf-8")
    for aid in ("T111.a1", "T111.a2"):
        (t_s1 / "atoms" / aid).mkdir(parents=True)
        (t_s1 / "atoms" / aid / "result.json").write_text(
            json.dumps({"atom_id": aid, "status": "UNKNOWN"}), encoding="utf-8")
    manifest = [{"task_id": "T111", "atom_id": aid, "frozen_irt_beta": 0.0, "frozen_scheme_weight": 1.0,
                 "irt_calibration_reg": 0.5, "verdicts_17m_v5_h2": {"base_m": "PASS"}} for aid in ("T111.a1", "T111.a2")]
    monkeypatch.setattr(ME, "OUT_12M", out_12m)

    audit = ME.audit_model_health("m", manifest, min_unk_heal=2)
    assert audit["heal_candidate_tasks"] == [] and audit["s1_zero_shots_pct"] == 0.0
    rm_scen, _, _ = ME.clean_s1s2_recover("m", {"T111"})
    assert rm_scen == 0 and (t_s1 / "scenarios" / "telemetry" / "evidence_pack.json").is_file()


def test_discover_package_entries_manifest_and_nested(tmp_path: Path) -> None:
    # 1. Flat manifest.csv package
    flat = tmp_path / "flat_pkg"
    (flat / "T3_817_3_breakfast").mkdir(parents=True)
    (flat / "T3_817_3_breakfast" / "index.html").write_text("<html/>", encoding="utf-8")
    (flat / "u_9_alert").mkdir(parents=True)
    (flat / "u_9_alert" / "index.html").write_text("<html/>", encoding="utf-8")
    (flat / "manifest.csv").write_text("T3_817_3_breakfast,10/10\nu_9_alert,7/7\n", encoding="utf-8")
    entries = ME.discover_package_entries(flat)
    assert set(entries.keys()) == {"T003", "U009"}

    # 2. Nested checkpoints package
    nested = tmp_path / "nested_pkg"
    (nested / "T010" / "builds" / "cp3" / "game").mkdir(parents=True)
    (nested / "T010" / "builds" / "cp3" / "game" / "index.html").write_text("cp3", encoding="utf-8")
    (nested / "T010" / "builds" / "cp6" / "game").mkdir(parents=True)
    (nested / "T010" / "builds" / "cp6" / "game" / "index.html").write_text("cp6", encoding="utf-8")
    entries2 = ME.discover_package_entries(nested)
    assert "T010" in entries2
    assert "cp6" in entries2["T010"]


def test_parse_log_progress_sliding_window(tmp_path: Path) -> None:
    lp = tmp_path / "eval_test.log"
    lp.write_text(
        "\n".join([
            "[STAGE2] models=['m1'] pending_atoms=100 across 100 batches | skipped_s1_decided=0 skipped_s2_existing=0 | total_api_conc=45",
            "[STAGE2 CH1#1] batch 10/100 (m1/T003, 4a) | totals={'PASS': 5, 'FAIL': 3, 'UNKNOWN': 2} | elapsed=60s",
            "[STAGE2 CH2#2] batch 20/100 (m1/T008, 4a) | totals={'PASS': 10, 'FAIL': 6, 'UNKNOWN': 4} | elapsed=120s",
            "[STAGE2 CH3#3] batch 30/100 (m1/T009, 4a) | totals={'PASS': 15, 'FAIL': 9, 'UNKNOWN': 6} | elapsed=180s",
            "[LLM-HTTP-ERR] attempt=1/3 HTTP 429: rate_limited",
            "[LLM-ERR] attempt=1/3 TimeoutError: The read operation timed out",
        ]),
        encoding="utf-8",
    )
    info = MON.parse_log_progress(lp)
    assert info["phase"] == "stage2"
    assert info["done"] == 30
    assert info["total"] == 100
    assert info["pct"] == 30.0
    assert info["rate_per_min"] == 10.0
    assert info["eta_s"] == 420.0
    assert info["err_429"] == 1
    assert info["err_timeout"] == 1
    assert info["channel_hits"]["CH1"] == 1
    assert info["channel_hits"]["CH2"] == 1
    assert info["channel_hits"]["CH3"] == 1


def test_audit_model_health_and_monitor_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out_12m = tmp_path / "eval_results_12models"
    logs_dir = out_12m / "_logs"
    mon_dir = out_12m / "eval_monitor"
    logs_dir.mkdir(parents=True)
    mon_dir.mkdir(parents=True)

    manifest = [
        {
            "task_id": "T003",
            "atom_id": "T003.a1",
            "frozen_irt_beta": 0.0,
            "frozen_scheme_weight": 1.0,
            "irt_calibration_reg": 0.5,
            "verdicts_17m_v5_h2": {"base_m": "PASS"},
        },
        {
            "task_id": "T003",
            "atom_id": "T003.a2",
            "frozen_irt_beta": 0.5,
            "frozen_scheme_weight": 1.0,
            "irt_calibration_reg": 0.5,
            "verdicts_17m_v5_h2": {"base_m": "FAIL"},
        },
        {
            "task_id": "T003",
            "atom_id": "T003.a3",
            "frozen_irt_beta": -0.5,
            "frozen_scheme_weight": 1.0,
            "irt_calibration_reg": 0.5,
            "verdicts_17m_v5_h2": {"base_m": "PASS"},
        },
    ]
    manifest_path = out_12m / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    # Populate synthetic Stage 1 + Stage 2 results for demo_model
    s1_t = out_12m / "demo_model" / "stage1_route_a_v5" / "demo_model" / "T003"
    (s1_t / "scenarios" / "sc_bad").mkdir(parents=True)
    (s1_t / "scenarios" / "sc_bad" / "evidence_pack.json").write_text(
        json.dumps({"shots": [], "errors": ["timeout"]}), encoding="utf-8"
    )
    (s1_t / "summary.json").write_text("{}", encoding="utf-8")
    (s1_t / "atoms" / "T003.a1").mkdir(parents=True)
    (s1_t / "atoms" / "T003.a1" / "result.json").write_text(
        json.dumps({"atom_id": "T003.a1", "status": "PASS"}), encoding="utf-8"
    )

    s2_t = out_12m / "demo_model" / "stage2_hybrid_v2" / "demo_model" / "T003"
    for aid in ("T003.a2", "T003.a3"):
        (s2_t / aid).mkdir(parents=True)
        (s2_t / aid / "result.json").write_text(
            json.dumps({
                "atom_id": aid,
                "status": "UNKNOWN",
                "reason": "insufficient_evidence",
                "provenance": {"scenario_match_tier": "exact_or_parent", "attached_shots_count": 1},
            }),
            encoding="utf-8",
        )

    monkeypatch.setattr(ME, "OUT_12M", out_12m)
    audit = ME.audit_model_health("demo_model", manifest, min_unk_heal=2)
    assert audit["tasks"] == 1
    assert audit["s2_exact_tier_pct"] == 100.0
    assert audit["judge_errors"] == 0
    assert audit["heal_candidate_tasks"] == ["T003"]

    # Test FastAPI monitor endpoints
    monkeypatch.setattr(MON, "OUT_12M", out_12m)
    monkeypatch.setattr(MON, "LOGS_DIR", logs_dir)
    monkeypatch.setattr(MON, "MONITOR_DIR", mon_dir)
    monkeypatch.setattr(MON, "STATE_DIR", mon_dir / "_monitor_state")
    monkeypatch.setattr(MON, "CONC_FILE", mon_dir / "concurrency_config.json")
    monkeypatch.setattr(MON, "V31_MANIFEST", manifest_path)
    monkeypatch.setattr(MON, "_MANIFEST_CACHE", None)
    monkeypatch.setattr(MON, "_MODEL_CACHE", {})

    client = TestClient(MON.app)
    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "HardBench-Core v3.1" in r_idx.text

    r_ov = client.get("/api/overview")
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert len(ov["live_models"]) == 1
    assert ov["live_models"][0]["model"] == "demo_model"
    assert ov["live_models"][0]["s2_exact_tier_pct"] == 100.0

    r_det = client.get("/api/models/demo_model/details")
    assert r_det.status_code == 200
    det = r_det.json()
    assert det["tasks"][0]["task_id"] == "T003"
    assert det["tasks"][0]["unknown"] == 2

    r_conc = client.get("/api/concurrency")
    assert r_conc.status_code == 200
    assert "CH1" in r_conc.json()["config"]["channels"]
