"""Offline test suite for the HardBench37 selective video-recording policy.

Zero API, zero credentials, read-only against every historical artifact.
Covers (P0 acceptance for this deliverable):

  A. 策略映射正确性 —— 三基准模型（gpt6astra/opus5.5/opus5）默认开、其余默认关，
     并把清单钉到真实饱和 scope 工件（saturated-atom-scope.json required_models）。
  B. CLI 覆盖 —— --record-video/--no-record-video 覆盖默认；基准模型关视频需要
     --allow-benchmark-video-off（audit_downgrade 记账）。
  C. P0-A launcher 集成 —— profiles record_video 字段校验/矛盾拒绝/模型名解析
     （manifest 权威）、check_summary 与 acceptance 落盘、采集边界强制
     （ON 断言 / OFF 三面一致改写 / 回执永不谎报）。
  D. 冻结证据锚点（只读负向锚定）—— scene_harness.py:861 契约行、冻结 driver
     恒 True 的视频面、full driver 的既有 policy.record_video opt-out、
     P0-A 交付件字节不被改动。

Run:  python3 -m pytest test_video_policy.py -q
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import types

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "optimization-launcher-baseline-v1"))

import video_policy as VP  # noqa: E402
import launcher_integration as LI  # noqa: E402
import launch_template as T  # noqa: E402

EXAMPLE_PROFILE = HERE / "profiles" / "t092-v97-example-with-record-video.json"
P0A_EXAMPLE_PROFILE = (ROOT / "optimization-launcher-baseline-v1" / "profiles"
                       / "t092-v97-example.json")
SCENE_HARNESS = ROOT / "actor-evidence-v61" / "app" / "services" / "scene_harness.py"
ARTIFACT_DRIVER = (ROOT / "actor-evidence-v61" / "scripts"
                   / "run_artifact_validation.py")
FULL_DRIVER = (ROOT / "actor-evidence-v61" / "scripts"
               / "run_full_task_evaluation.py")
SATURATED_SCOPE = ROOT / "saturated-atom-scope.json"

NON_BENCHMARK_MODELS = [
    "glm-4.7", "minimax-m2.1", "qwen3.7-plus", "gemini-3-flash",
    "claude-opus-4", "some-unknown-model",
]


# ----------------------------------------------------------------- fixtures

@pytest.fixture(autouse=True)
def offline_and_clean_install():
    """零网络零凭据；每个用例后卸载集成，禁止跨用例污染 launch_template。"""
    assert getattr(T, "_video_policy_integration", None) is None
    yield
    integration = getattr(T, "_video_policy_integration", None)
    if integration is not None:
        integration.uninstall()
    assert getattr(T, "_video_policy_integration", None) is None


# =========================================================== A. 策略映射

def test_three_benchmark_models_default_on():
    for model in VP.BENCHMARK_VIDEO_MODELS:
        assert VP.default_record_video(model) is True
        assert VP.is_benchmark_model(model) is True


def test_other_models_default_off():
    for model in NON_BENCHMARK_MODELS:
        assert VP.default_record_video(model) is False, model


def test_exact_match_semantics():
    # 仅容忍首尾空白；大小写敏感（语料 id 均为小写）；子串不算命中。
    assert VP.is_benchmark_model(" opus5.5 ") is True
    assert VP.is_benchmark_model("opus5.5\n") is True
    assert VP.is_benchmark_model("Opus5.5") is False
    assert VP.is_benchmark_model("opus5.5x") is False
    assert VP.is_benchmark_model("gpt6astra-2") is False
    assert VP.is_benchmark_model(None) is False
    assert VP.default_record_video("") is False


def test_mapping_pinned_to_real_saturated_scope():
    """清单必须逐字节钉到真实 scope 工件（不是手抄的自由字符串）。"""
    scope = json.loads(SATURATED_SCOPE.read_text(encoding="utf-8"))
    assert scope["schema"].startswith("hardbench")
    assert set(scope["required_models"]) == set(VP.BENCHMARK_VIDEO_MODELS)
    assert sorted(scope["required_models"]) == ["gpt6astra", "opus5", "opus5.5"]


def test_resolve_precedence_cli_over_declared_over_default():
    benchmark = VP.resolve_record_video("opus5.5")
    assert (benchmark.record_video, benchmark.basis) == (
        True, VP.BASIS_BENCHMARK)

    declared = VP.resolve_record_video("opus5.5", declared=True)
    assert (declared.record_video, declared.basis, declared.declared) == (
        True, VP.BASIS_DECLARED, True)

    cli = VP.resolve_record_video("opus5.5", declared=True, cli_override=True)
    assert (cli.record_video, cli.basis) == (True, VP.BASIS_CLI)

    non_benchmark = VP.resolve_record_video("glm-4.7")
    assert (non_benchmark.record_video, non_benchmark.basis) == (
        False, VP.BASIS_NON_BENCHMARK)

    forced_on = VP.resolve_record_video("glm-4.7", cli_override=True)
    assert (forced_on.record_video, forced_on.basis) == (True, VP.BASIS_CLI)
    assert forced_on.audit_upgrade is True and forced_on.audit_downgrade is False


def test_resolve_type_strictness():
    for bad_kwargs in ({"declared": "yes"}, {"declared": 1},
                       {"cli_override": "on"}, {"cli_override": 0}):
        with pytest.raises(VP.PolicyViolation):
            VP.resolve_record_video("opus5.5", **bad_kwargs)
    for bad_model in ("", "   ", None, 5):
        with pytest.raises(VP.PolicyViolation):
            VP.resolve_record_video(bad_model)


def test_benchmark_off_requires_explicit_acknowledgment():
    # 无声关闭基准模型视频 = 审计通道降级 → 默认拒绝。
    with pytest.raises(VP.PolicyViolation, match="allow_benchmark_off"):
        VP.resolve_record_video("gpt6astra", cli_override=False)
    with pytest.raises(VP.PolicyViolation):
        VP.resolve_record_video("opus5", declared=False)
    # 显式确认后放行，但记录 audit_downgrade。
    allowed = VP.resolve_record_video(
        "gpt6astra", cli_override=False, allow_benchmark_off=True)
    assert allowed.record_video is False
    assert allowed.audit_downgrade is True
    # 非基准模型默认关不需要任何确认，也不是降级。
    plain_off = VP.resolve_record_video("glm-4.7")
    assert plain_off.record_video is False and plain_off.audit_downgrade is False


def test_decision_record_is_json_audit_document():
    decision = VP.resolve_record_video("opus5.5")
    record = decision.decision_record()
    assert record["schema"] == "hardbench37-video-policy/v1"
    assert record["model"] == "opus5.5" and record["record_video"] is True
    assert record["benchmark_video_models"] == ["gpt6astra", "opus5.5", "opus5"]
    provenance = record["provenance"]
    for anchor in ("user_ruling", "contract_evidence",
                   "saturated_scope_evidence", "v3_review_evidence"):
        assert isinstance(provenance[anchor], str) and provenance[anchor]
    assert "scene_harness.py:861" in provenance["contract_evidence"]
    assert "2026-11-16 17:00" in provenance["user_ruling"]
    json.dumps(record)  # 可整体落盘


# ============================================================== B. CLI 覆盖

class _Stdout:
    def __init__(self):
        self.chunks = []

    def __enter__(self):
        self._original = sys.stdout
        sys.stdout = types.SimpleNamespace(
            write=self.chunks.append, flush=lambda: None)
        return self

    def __exit__(self, *exc):
        sys.stdout = self._original


def _cli_json(argv):
    with _Stdout() as captured:
        code = VP.main(argv)
    text = "".join(captured.chunks)
    return code, (json.loads(text) if text.strip().startswith("{") else None)


def test_cli_mapping_three_on_others_off():
    for model in VP.BENCHMARK_VIDEO_MODELS:
        code, record = _cli_json(["--model", model])
        assert code == 0 and record["record_video"] is True
        assert record["basis"] == VP.BASIS_BENCHMARK
    code, record = _cli_json(["--model", "glm-4.7"])
    assert code == 0 and record["record_video"] is False


def test_cli_override_forces_on_for_non_benchmark():
    code, record = _cli_json(["--model", "minimax-m2.1", "--record-video"])
    assert code == 0
    assert record["record_video"] is True
    assert record["basis"] == VP.BASIS_CLI and record["audit_upgrade"] is True


def test_cli_no_record_video_needs_allow_flag_on_benchmark():
    code, _ = _cli_json(["--model", "opus5", "--no-record-video"])
    assert code == 2  # 基准模型保护：无声拒绝
    code, record = _cli_json(["--model", "opus5", "--no-record-video",
                              "--allow-benchmark-video-off"])
    assert code == 0
    assert record["record_video"] is False and record["audit_downgrade"] is True


def test_cli_declared_resolution():
    code, record = _cli_json(["--model", "opus5.5", "--declared", "on"])
    assert code == 0 and record["record_video"] is True
    code, _ = _cli_json(["--model", "opus5.5", "--declared", "off"])
    assert code == 2  # 声明关基准模型视频同样需要显式确认


# ================================================== C. P0-A launcher 集成

def test_install_uninstall_roundtrip():
    originals = {name: getattr(T, name) for name in
                 ("load_profile", "check_summary", "expected_acceptance",
                  "guarded_runner")}
    integration = LI.install(T)
    assert getattr(T, "_video_policy_integration", None) is integration
    for name, original in originals.items():
        assert getattr(T, name) is not original
    integration.uninstall()
    for name, original in originals.items():
        assert getattr(T, name) is original


def test_real_p0a_profile_default_resolution_benchmark_on():
    """真实 T092 v94/v97 冻结材料批（P0-A 原例 profile，零改动）：被评模型
    opus5.5 → 基准模型 → 默认解析即开（无字段也开，映射来自 manifest）。"""
    LI.install(T)
    profile = T.load_profile(P0A_EXAMPLE_PROFILE)
    decision = profile["_video"]
    assert decision.model == "opus5.5"
    assert profile["_video_model_source"] == "manifest.tasks[].model"
    assert decision.record_video is True
    assert decision.basis == VP.BASIS_BENCHMARK
    assert decision.audit_downgrade is False
    assert profile["_video_record"]["schema"] == VP.POLICY_SCHEMA


def test_annotated_example_profile_declares_the_field():
    """带 record_video 字段的注解版示例：显式声明生效（basis=profile-declared）。"""
    LI.install(T)
    profile = T.load_profile(EXAMPLE_PROFILE)
    decision = profile["_video"]
    assert decision.model == "opus5.5"
    assert decision.record_video is True
    assert decision.basis == VP.BASIS_DECLARED
    assert decision.declared is True and decision.cli_override is None


def test_check_summary_and_acceptance_carry_the_decision():
    LI.install(T)
    profile = T.load_profile(EXAMPLE_PROFILE)
    summary = T.check_summary(profile)
    assert summary["video_policy"]["model"] == "opus5.5"
    assert summary["video_policy"]["record_video"] is True
    enforcement = summary["video_policy_enforcement"]
    assert len(enforcement["surfaces"]) == 3
    assert enforcement["known_boundaries"] == list(LI.KNOWN_BOUNDARIES)
    acceptance = T.expected_acceptance(profile)
    assert acceptance["video_policy"] == profile["_video_record"]


def _write_profile_variant(tmp_path, **mutations):
    profile = json.loads(EXAMPLE_PROFILE.read_text(encoding="utf-8"))
    for key, value in mutations.items():
        if value is None:
            profile.pop(key, None)
        else:
            profile[key] = value
    variant = tmp_path / "variant-profile.json"
    variant.write_text(json.dumps(profile, indent=2, ensure_ascii=True) + "\n",
                       encoding="utf-8")
    return variant


def test_profile_field_type_and_contradiction_refused(tmp_path):
    LI.install(T)
    bad_type = _write_profile_variant(tmp_path, record_video="yes")
    with pytest.raises(T.Stopped, match="record_video must be a boolean"):
        T.load_profile(bad_type)
    contradictory = _write_profile_variant(tmp_path, record_video=True)
    document = json.loads(contradictory.read_text(encoding="utf-8"))
    document["policy"]["record_video"] = False
    contradictory.write_text(json.dumps(document, indent=2) + "\n",
                             encoding="utf-8")
    with pytest.raises(T.Stopped, match="contradict each other"):
        T.load_profile(contradictory)


def test_benchmark_protection_surfaces_as_launcher_stop(tmp_path):
    off_on_benchmark = _write_profile_variant(tmp_path, record_video=False)
    LI.install(T)
    with pytest.raises(T.Stopped, match="Video policy refused this profile"):
        T.load_profile(off_on_benchmark)
    getattr(T, "_video_policy_integration").uninstall()
    # 显式确认后放行并记账降级。
    LI.install(T, allow_benchmark_off=True)
    profile = T.load_profile(off_on_benchmark)
    assert profile["_video"].record_video is False
    assert profile["_video"].audit_downgrade is True


def test_cli_override_cannot_contradict_frozen_policy_bytes(tmp_path):
    pinned = _write_profile_variant(tmp_path, record_video=None)
    document = json.loads(pinned.read_text(encoding="utf-8"))
    # 批已把 record_video 钉进冻结 policy 字节（=false，B3 所指既有 opt-out 字段）；
    # 运行时 --record-video 覆盖（true）与冻结字节矛盾 → 拒绝，要求重钉 manifest。
    document["policy"]["record_video"] = False
    pinned.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    LI.install(T, cli_override=True)
    with pytest.raises(T.Stopped, match="re-pin the manifest"):
        T.load_profile(pinned)


def test_model_resolution_manifest_is_authoritative(tmp_path):
    LI.install(T)
    spoofed = _write_profile_variant(tmp_path, model="not-a-benchmark")
    with pytest.raises(T.Stopped, match="manifest is authoritative"):
        T.load_profile(spoofed)


# ------------------------------------------- 采集边界强制（合成 driver 命名空间）

class _SyntheticDriver:
    """与冻结 driver 同位形的最小命名空间（execute_plan / validate / receipt）。"""

    def __init__(self, work: Path):
        self.work = work
        self.execute_calls = []
        self.validate_calls = []
        self.receipt_writes = []

        async def execute_plan(game, entry, plan, work_dir, **kwargs):
            self.execute_calls.append(kwargs.copy())
            return {"work": str(work_dir)}

        def validate_captured_runtime(plan, runtime, work_dir,
                                      record_video=False, *args, **kwargs):
            self.validate_calls.append({"record_video": record_video})
            return True

        def capture_receipt(work_dir, game_hashes):
            receipt = Path(work_dir) / "capture-completed.json"
            receipt.write_text(json.dumps(
                {"files": {"runtime.json": "0" * 64}, "game_sha256": game_hashes,
                 "record_video": True}) + "\n", encoding="utf-8")
            self.receipt_writes.append(str(receipt))
            return None

        self.execute_plan = execute_plan
        self.validate_captured_runtime = validate_captured_runtime
        self.capture_receipt = capture_receipt


@pytest.fixture
def work_dir(tmp_path):
    work = tmp_path / "T092" / "C10#1"
    work.mkdir(parents=True)
    return work


def test_enforcement_on_mode_passes_through_and_asserts(work_dir):
    driver = _SyntheticDriver(work_dir)
    decision = VP.resolve_record_video("opus5.5")
    with LI.video_capture_enforcement(T, driver, decision) as ledger:
        asyncio.run(driver.execute_plan("game", "index.html", {}, work_dir,
                                        record_video=True))
        assert driver.execute_calls[-1]["record_video"] is True
        # 冻结 driver 现世代恒传 True；若某世代自行传 False → 响亮拒绝。
        with pytest.raises(T.Stopped, match="video-ON decision"):
            asyncio.run(driver.execute_plan("game", "index.html", {},
                                            work_dir, record_video=False))
    assert ledger == [{"surface": "execute_plan", "incoming": True,
                       "outgoing": True, "work": str(work_dir)}]


def test_enforcement_off_mode_rewrites_all_three_surfaces(work_dir):
    driver = _SyntheticDriver(work_dir)
    decision = VP.resolve_record_video("glm-4.7")  # 非基准默认关
    assert decision.record_video is False
    with LI.video_capture_enforcement(T, driver, decision) as ledger:
        # 冻结 driver 调用形态：execute_plan 显式 record_video=True。
        asyncio.run(driver.execute_plan("game", "index.html", {}, work_dir,
                                        record_video=True))
        assert driver.execute_calls[-1]["record_video"] is False
        driver.validate_captured_runtime({}, [], work_dir, record_video=True)
        assert driver.validate_calls[-1]["record_video"] is False
        driver.capture_receipt(work_dir, {"game/index.html": "1" * 64})
        receipt = json.loads((work_dir / "capture-completed.json")
                             .read_text(encoding="utf-8"))
        # 回执永不谎报：OFF 采集的回执旗标必须是 False。
        assert receipt["record_video"] is False
        assert receipt["files"] == {"runtime.json": "0" * 64}
    surfaces = {entry["surface"]: entry for entry in ledger}
    assert set(surfaces) == {"execute_plan", "validate_captured_runtime",
                             "capture_receipt"}
    assert all(entry["outgoing"] is False for entry in ledger)
    assert surfaces["execute_plan"]["incoming"] is True


def test_wrapped_guarded_runner_composes_enforcement(work_dir):
    entered = []
    original_guarded_runner = T.guarded_runner

    @contextmanager
    def recording_guarded_runner(profile, modules, guard):
        entered.append("original")
        yield

    T.guarded_runner = recording_guarded_runner
    integration = None
    try:
        integration = LI.install(T)
        driver = _SyntheticDriver(work_dir)
        profile = {"_video": VP.resolve_record_video("opus5.5")}
        with T.guarded_runner(profile, (driver, None, None), None):
            assert entered == ["original"]  # 原 guarded_runner 先进入（内层）
            asyncio.run(driver.execute_plan("g", "i", {}, work_dir,
                                            record_video=True))
        assert driver.execute_calls[-1]["record_video"] is True
        assert integration.enforcement_logs, "ledger must be captured"
    finally:
        if integration is not None:
            integration.uninstall()
        T.guarded_runner = original_guarded_runner


def test_run_cli_strips_video_flags_and_delegates(monkeypatch):
    delegated = {}
    monkeypatch.setattr(
        T, "main", lambda argv: delegated.update(argv=argv) or 0)
    code = LI.run_cli(T, ["--record-video", "--profile", "x.json", "--check"])
    assert code == 0
    assert delegated["argv"] == ["--profile", "x.json", "--check"]
    integration = getattr(T, "_video_policy_integration")
    assert integration.cli_override is True


# ============================================ D. 冻结证据锚点（只读负向锚定）

def _line(path: Path, number: int) -> str:
    return path.read_text(encoding="utf-8").splitlines()[number - 1]


def test_contract_line_861_raw_video_never_consumed():
    line = _line(SCENE_HARNESS, 861)
    assert ("Raw video is NOT attached, decoded or viewable by build, "
            "review or judge models") in line
    assert "whole-scenario video is archived for replay" in line


def test_frozen_artifact_driver_hardcodes_video_true():
    """P0-A launcher 所驱动的冻结 driver 视频面恒 True —— 集成改写面的依据。"""
    lines = ARTIFACT_DRIVER.read_text(encoding="utf-8").splitlines()
    # capture_receipt 回执旗标字面 True（:768）
    assert any('"record_video": True' in line for line in lines)
    # reuse_capture 只复用 record_video=True 回执（:845）
    assert any('receipt.get("record_video") is not True' in line
               for line in lines)
    # execute_plan 调用点显式 record_video=True（:1140）
    assert any("execute_plan(" in line and "record_video=True" in line
               for line in lines)
    # 自有采集校验硬编码 record_video=True（:1094/:1158）
    assert any("validate_captured_runtime" in line and "record_video=True" in line
               for line in lines)


def test_full_driver_keeps_the_existing_policy_opt_out():
    """B3 所指「既有 policy 字段」：full/builder 路径原生支持 policy.record_video。"""
    source = FULL_DRIVER.read_text(encoding="utf-8")
    assert 'record_video = policy.get("record_video", True)' in source
    assert "policy.record_video=false opts out" in source
    assert '"record_video": record_video' in source


def test_p0a_example_profile_unchanged_bytes():
    """本交付不改动 P0-A 已交付文件（acceptance 钉扎其字节）。"""
    assert P0A_EXAMPLE_PROFILE.is_file()
    text = P0A_EXAMPLE_PROFILE.read_text(encoding="utf-8")
    assert "record_video" not in text, (
        "P0-A example profile must stay byte-identical; the annotated variant "
        "lives in optimization-video-policy-v1/profiles/")
