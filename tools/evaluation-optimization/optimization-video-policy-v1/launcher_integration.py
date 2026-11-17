"""launcher_integration — 选择性视频录制策略与 P0-A 共享基线 launcher 的集成 patch。

对象：``optimization-launcher-baseline-v1/launch_template.py``（P0-A 交付件）。
本文件是它的**增量集成 patch**：不改动 P0-A 已交付文件的任何字节（其
``launcher_template_sha256`` 已被 acceptance 记录钉扎，原地修改会使所有既有
acceptance 模板过期 —— 与 optimization-adaptive-throttle-v1 的
``launcher_integration.py`` 同一先例：策略能力以 runtime 安装方式进入 launcher，
冻结件保持冻结）。原生采纳时只需三行（见 README「原生采纳 diff」）：

    import launcher_integration
    launcher_integration.install(launch_template)          # 或粘贴等价三行
    launcher_integration.run_cli(launch_template, argv)    # 带 CLI 覆盖入口

安装后 launcher 获得：

  1. **profiles 支持 record_video 字段**（顶层 ``record_video`` 与
     ``policy.record_video``，二者同时出现必须相等）；生效值由
     ``video_policy`` 模块按模型名解析（基准三模型 gpt6astra/opus5.5/opus5
     → True；其余 → False），不再由任何一处硬编码。
  2. **模型名来源**：冻结 manifest 的 ``tasks[*].model``（全批必须同一名）；
     manifest 无该字段时才允许 profile 顶层 ``model`` 兜底；两者同时出现且
     不同 → 拒绝（防策略逃逸）。manifest 有值时 manifest 永远权威。
  3. **一致性闸**：``policy.record_video`` 是冻结批字节的一部分
     （validate_material 已有 manifest policy == profile policy 的逐字相等
     检查）；生效决策与之矛盾（含 CLI 覆盖矛盾）→ 响亮 Stopped，要求重钉
     manifest 而不是运行时绕开。
  4. **判票不受影响**：策略只作用于 capture 侧整段视频；判票必需模态
     （state/event/image/source —— 截图、observe_js、事件、源引用）原样保留
     （scene_harness.py:861 契约：raw video 永不进 build/review/judge）。
  5. **采集边界强制**（包住 P0-A ``guarded_runner`` 内层，与 launcher 自身
     patch.object(driver, ...) 同一机制、同一层）：
       - 生效 ON：driver.execute_plan 的 record_video 入参必须为 True（冻结
         driver 现世代恒传 True），否则响亮 Stopped；行为零改动。
       - 生效 OFF：对冻结 driver 的三个视频面做**一致**改写——
         execute_plan(record_video=False)、validate_captured_runtime(
         record_video=False)、capture_receipt 回执旗标改写为 False ——
         回执永不谎报（receipt 声明的永远等于实际采集的）。
  6. **审计落盘**：decision record（schema hardbench37-video-policy/v1，
     含用户裁决、契约与语料证据锚点）进入 ``--check`` 摘要与
     main-acceptance 期望（``video_policy`` 块），MAIN 审批即绑定视频决策。

已知边界（如实记录，见 KNOWN_BOUNDARIES）：
  - 冻结 driver ``run_artifact_validation.py:845`` 的 reuse_capture 要求被复用
    回执 record_video 为 True —— OFF 采集在本 driver 世代不可被 capture-reuse。
  - 冻结 driver ``:915`` 写入 request.json 的 record_video 字面 True 本 patch
    不改写（它是 capture-reuse 全字典等式的一部分）；每候选的权威真相是
    capture-completed.json 回执（本 patch 已如实改写）。

零 API、零凭据、零网络：全部行为离线可测（test_video_policy.py）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import ExitStack, contextmanager
from functools import wraps
from pathlib import Path
from unittest.mock import patch

import video_policy

#: 集成层已知的边界（进入 check_summary 的 enforcement 块，如实申报）。
KNOWN_BOUNDARIES = (
    "frozen run_artifact_validation.py:845 reuse_capture only reuses "
    "record_video=True receipts: an OFF capture of this driver generation is "
    "terminal (not capture-reusable)",
    "frozen run_artifact_validation.py:915 writes request.json "
    "record_video:true verbatim; the per-candidate authoritative truth is the "
    "capture-completed.json receipt, which this patch corrects to the "
    "effective value",
)

_ENFORCEMENT_SURFACES = (
    "driver.execute_plan: record_video kwarg asserted/rewritten to the "
    "effective decision at the capture boundary",
    "driver.validate_captured_runtime: record_video argument aligned with the "
    "effective decision (OFF never requires video evidence)",
    "driver.capture_receipt: capture-completed.json record_video flag "
    "corrected to the effective decision (receipts never lie)",
)


class LauncherVideoPolicy:
    """安装在 launch_template 模块上的视频策略集成（可卸载，供测试）。"""

    def __init__(self, template, *, cli_override=None, allow_benchmark_off=False):
        self.template = template
        self.cli_override = cli_override
        self.allow_benchmark_off = allow_benchmark_off
        self.enforcement_logs = []
        self._originals = {}
        self._installed = False

    # -- 安装 / 卸载 ---------------------------------------------------------

    def install(self):
        T = self.template
        if getattr(T, "_video_policy_integration", None) is not None:
            raise RuntimeError("video policy integration is already installed")
        for name in ("load_profile", "check_summary", "expected_acceptance",
                     "guarded_runner"):
            self._originals[name] = getattr(T, name)

        @wraps(self._originals["load_profile"])
        def load_profile(path):
            profile = self._originals["load_profile"](path)
            return self.resolve_profile_video(profile)

        @wraps(self._originals["check_summary"])
        def check_summary(profile):
            summary = self._originals["check_summary"](profile)
            summary["video_policy"] = profile["_video_record"]
            summary["video_policy_enforcement"] = self.enforcement_summary()
            return summary

        @wraps(self._originals["expected_acceptance"])
        def expected_acceptance(profile):
            document = self._originals["expected_acceptance"](profile)
            document["video_policy"] = profile["_video_record"]
            return document

        @wraps(self._originals["guarded_runner"])
        @contextmanager
        def guarded_runner(profile, modules, guard):
            with self._originals["guarded_runner"](profile, modules, guard):
                with video_capture_enforcement(
                        T, modules[0], profile["_video"]) as ledger:
                    self.enforcement_logs.append(ledger)
                    yield

        T.load_profile = load_profile
        T.check_summary = check_summary
        T.expected_acceptance = expected_acceptance
        T.guarded_runner = guarded_runner
        T._video_policy_integration = self
        self._installed = True
        return self

    def uninstall(self):
        if not self._installed:
            return
        T = self.template
        for name, original in self._originals.items():
            setattr(T, name, original)
        if getattr(T, "_video_policy_integration", None) is self:
            del T._video_policy_integration
        self._installed = False

    # -- profile 解析（纯逻辑，测试直接调用） --------------------------------

    def resolve_profile_video(self, profile):
        """校验 profile 的 record_video 字段并按策略解析生效值。

        挂载 ``profile["_video"]``（VideoPolicyDecision）、
        ``profile["_video_record"]``（审计记录）、``profile["_video_model"]``。
        拒绝语义与 P0-A 一致：raise Stopped。
        """
        T, Stopped = self.template, self.template.Stopped
        declared = profile.get("record_video")
        if "record_video" in profile and type(declared) is not bool:
            raise Stopped("Profile record_video must be a boolean (true/false), "
                          f"got {declared!r}")
        policy_declared = profile.get("policy", {}).get("record_video")
        if policy_declared is not None and type(policy_declared) is not bool:
            raise Stopped("Profile policy.record_video must be a boolean, "
                          f"got {policy_declared!r}")
        if (declared is not None and policy_declared is not None
                and declared != policy_declared):
            raise Stopped("Profile record_video and policy.record_video "
                          f"contradict each other ({declared!r} vs "
                          f"{policy_declared!r}); the frozen manifest policy "
                          "bytes are authoritative - fix the profile")
        if declared is None:
            declared = policy_declared
        model, source = self.resolve_model(profile)
        try:
            decision = video_policy.resolve_record_video(
                model, declared=declared, cli_override=self.cli_override,
                allow_benchmark_off=self.allow_benchmark_off)
        except video_policy.PolicyViolation as error:
            raise Stopped(f"Video policy refused this profile: {error}") from error
        if policy_declared is not None and policy_declared != decision.record_video:
            raise Stopped(
                "Effective record_video decision "
                f"({decision.record_video!r}) contradicts the pinned frozen "
                f"policy.record_video ({policy_declared!r}). The manifest "
                "policy bytes govern the batch: re-pin the manifest instead "
                "of overriding at runtime")
        profile["_video"] = decision
        profile["_video_record"] = decision.decision_record()
        profile["_video_model"] = model
        profile["_video_model_source"] = source
        return profile

    def resolve_model(self, profile):
        """模型名解析：manifest tasks[*].model（全批同一）权威；缺失才用
        profile 顶层 model 兜底；两者同时出现且不同 → 拒绝。"""
        T, Stopped = self.template, self.template.Stopped
        manifest_path = T.root_path(profile["identity"]["manifest"])
        manifest = T.read(manifest_path)
        models = {str(task.get("model")).strip()
                  for task in manifest.get("tasks") or []
                  if isinstance(task.get("model"), str) and task.get("model").strip()}
        manifest_model = models.pop() if len(models) == 1 else None
        if len(models) > 1:
            raise Stopped(f"Manifest {manifest_path} mixes evaluated models "
                          f"{sorted(models)}; one video policy per batch requires "
                          "a single model name in tasks[].model")
        profile_model = profile.get("model")
        if profile_model is not None and not (
                isinstance(profile_model, str) and profile_model.strip()):
            raise Stopped("Profile model must be a non-empty string when present")
        if profile_model is not None:
            profile_model = profile_model.strip()
        if manifest_model is not None and profile_model is not None \
                and manifest_model != profile_model:
            raise Stopped(f"Profile declares model {profile_model!r} but the "
                          f"frozen manifest says {manifest_model!r}; the "
                          "manifest is authoritative - remove or fix the "
                          "profile model field")
        if manifest_model is not None:
            return manifest_model, "manifest.tasks[].model"
        if profile_model is not None:
            return profile_model, "profile.model (manifest has no tasks[].model)"
        raise Stopped(
            f"Cannot resolve the video policy model: {manifest_path} carries no "
            "uniform tasks[].model and the profile declares no model. Declare "
            "one (the manifest field is preferred)")

    # -- 摘要 ----------------------------------------------------------------

    def enforcement_summary(self) -> dict:
        return {
            "surfaces": list(_ENFORCEMENT_SURFACES),
            "known_boundaries": list(KNOWN_BOUNDARIES),
            "cli_override": self.cli_override,
            "allow_benchmark_off": self.allow_benchmark_off,
        }


def install(template, *, cli_override=None, allow_benchmark_off=False
            ) -> LauncherVideoPolicy:
    """把视频策略安装进一个已加载的 launch_template 模块。"""
    return LauncherVideoPolicy(
        template, cli_override=cli_override,
        allow_benchmark_off=allow_benchmark_off).install()


# ------------------------------------------------- 采集边界强制（组件 5）

@contextmanager
def video_capture_enforcement(template, driver, decision):
    """在 P0-A guarded_runner 内层包住冻结 driver 的三个视频面。

    与 launcher 自身的 ``patch.object(driver, "execute_plan", execute)``
    （guarded_runner 组件 5/7 的机制）同一层：先进入原 guarded_runner（其
    patch 已生效），再进入本 patch —— 本层改写在最内层、离
    scene_harness.execute_plan 最近，launcher 的 guard 记账完全不受影响。

    ledger（yield 值）：每次跨越边界的调用一行
    ``{"surface", "incoming", "outgoing", "work"}``，进审计日志。
    """
    T, Stopped = template, template.Stopped
    ledger = []
    inner_execute = driver.execute_plan
    inner_validate = driver.validate_captured_runtime
    inner_receipt = driver.capture_receipt

    if decision.record_video:
        @wraps(inner_execute)
        async def execute(game, entry, plan, work, **kwargs):
            incoming = kwargs.get("record_video", True)
            if incoming is not True:
                raise Stopped(
                    f"{work}: frozen driver attempted "
                    f"record_video={incoming!r} under a video-ON decision for "
                    f"model {decision.model!r} (benchmark audit channel); "
                    f"refusing to let the audit replay channel silently close")
            ledger.append({"surface": "execute_plan", "incoming": True,
                           "outgoing": True, "work": str(work)})
            return await inner_execute(game, entry, plan, work, **kwargs)

        stack_items = [("execute_plan", execute, inner_execute)]
    else:
        @wraps(inner_execute)
        async def execute(game, entry, plan, work, **kwargs):
            incoming = kwargs.get("record_video", True)
            kwargs["record_video"] = False
            ledger.append({"surface": "execute_plan", "incoming": incoming,
                           "outgoing": False, "work": str(work)})
            return await inner_execute(game, entry, plan, work, **kwargs)

        @wraps(inner_validate)
        def validate_captured_runtime(plan, runtime, work, record_video=False,
                                      *args, **kwargs):
            ledger.append({"surface": "validate_captured_runtime",
                           "incoming": record_video, "outgoing": False,
                           "work": str(work)})
            return inner_validate(plan, runtime, work, *args,
                                  record_video=False, **kwargs)

        @wraps(inner_receipt)
        def capture_receipt(work, game_hashes):
            result = inner_receipt(work, game_hashes)
            receipt = Path(work) / "capture-completed.json"
            if receipt.is_file():
                document = json.loads(receipt.read_text(encoding="utf-8"))
                if document.get("record_video") is not False:
                    document["record_video"] = False
                    T.write(receipt, document)
                    ledger.append({"surface": "capture_receipt",
                                   "incoming": True, "outgoing": False,
                                   "work": str(work)})
            return result

        stack_items = [("execute_plan", execute, inner_execute),
                       ("validate_captured_runtime", validate_captured_runtime,
                        inner_validate),
                       ("capture_receipt", capture_receipt, inner_receipt)]

    with ExitStack() as stack:
        for name, wrapper, _original in stack_items:
            stack.enter_context(patch.object(driver, name, wrapper))
        yield ledger


# ------------------------------------------------------------------ CLI 面

def run_cli(template, argv=None) -> int:
    """带视频策略 CLI 覆盖的 launcher 入口。

    解析并摘除 ``--record-video/--no-record-video/--allow-benchmark-video-off``，
    安装策略，其余参数原样交给 launch_template.main。
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="launch_template +video-policy", add_help=False)
    video_policy.add_cli_arguments(parser)
    known, rest = parser.parse_known_args(argv)
    cli_override, allow = video_policy.cli_override_from_args(known)
    install(template, cli_override=cli_override, allow_benchmark_off=allow)
    return template.main(rest)


if __name__ == "__main__":
    HERE = Path(__file__).resolve().parent
    sys.path[:0] = [str(HERE), str(HERE.parent / "optimization-launcher-baseline-v1")]
    import launch_template as _T  # noqa: E402
    raise SystemExit(run_cli(_T))
