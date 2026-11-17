"""test_p6_5_prompt_kinds — P6-5 边界回归测试（P1-A 清单的 video/audio 修正）。

v8b 发现：P1-A 的 ``mandatory_evidence_kinds`` 指令块把 ``video``（71 atom）
列为"逐类至少一引"的强制类——但 host 从不收 video 引用（video 义务由
``video_pass_requirement`` 块的 >=2 张时间戳 image 引用判定，门禁自身的
逐类检查也从不要 video 引用，见 atomic_scene.py:1063 ``required - {"video"}``）；
``audio``（24 atom）被列为 mandatory 却完全不可满足。

修复（纯 prompt 材料，补丁 ``p6-5-prompt-video-audio.patch``，目标
optimization-prompt-evidence-v1/actor-pe-v1/app/services/scene_payload.py，
actor 冻结只读故以 patch 交付）：

  - video / audio 从 mandatory 清单（common 与每条 alternative 路线）排除；
  - 其余类（state/geometry/image/event/source，code 经 source 满足）保持
    mandatory，逐类清单行为不变；
  - notice 明示两类永不入清单/永不被引用，并删除旧的
    "video = the judged timestamped rendered frame sequence" 模态指令。

本套件把 actor 的 scene_payload.py 复制到临时目录、用 /usr/bin/patch 应用
补丁后加载执行（零网络零凭据零 actor 改写），并加载未打补丁的原文件作
负侧对照（证明补丁正是行为差量）。
"""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FIX_DIR = Path(__file__).resolve().parent
ACTOR = (FIX_DIR.parent / "optimization-prompt-evidence-v1" / "actor-pe-v1")
SCENE_PAYLOAD = ACTOR / "app" / "services" / "scene_payload.py"
PATCH = FIX_DIR / "p6-5-prompt-video-audio.patch"

_ACTOR_ON_PATH = False


def _load_snapshot(scene_payload_path, module_name):
    """按唯一模块名加载一份 scene_payload._judgment_check_snapshot。

    ``from scripts.evidence_routing import CODE_KINDS`` 经 actor 目录解析
    （两份拷贝字节一致，加载一次即可共享）。
    """
    global _ACTOR_ON_PATH
    if not _ACTOR_ON_PATH:
        sys.path.insert(0, str(ACTOR))
        _ACTOR_ON_PATH = True
    spec = importlib.util.spec_from_file_location(module_name,
                                                  str(scene_payload_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._judgment_check_snapshot


class PatchedChecklistTests(unittest.TestCase):
    """补丁后的清单生成：video/audio 排除，其余类保持。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        scratch = Path(cls._tmp.name) / "actor-p6-5-patched"
        (scratch / "app" / "services").mkdir(parents=True)
        shutil.copyfile(SCENE_PAYLOAD, scratch / "app" / "services"
                        / "scene_payload.py")
        subprocess.run(["patch", "-p1", "-d", str(scratch), "-i", str(PATCH)],
                       check=True, capture_output=True, text=True)
        cls.snapshot = staticmethod(_load_snapshot(
            scratch / "app" / "services" / "scene_payload.py",
            "p6_5_patched_scene_payload"))
        cls.base_snapshot = staticmethod(_load_snapshot(
            SCENE_PAYLOAD, "p6_5_unpatched_scene_payload"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    # -- 构造 -----------------------------------------------------------
    @staticmethod
    def spec(evidence_kinds, anyof=None):
        contract = {"evidence": [{"kind": kind} for kind in evidence_kinds]}
        if anyof is not None:
            contract["evidence_any_of"] = [[{"kind": kind} for kind in route]
                                           for route in anyof]
        return {"detailed_rubrics": {"rubrics": [
            {"atoms": [{"id": "atom-1", "contract": contract}]}]}}

    def checklist(self, evidence_kinds, anyof=None):
        snap = self.snapshot(self.spec(evidence_kinds, anyof), "atom-1", "case-x")
        return snap["mandatory_evidence_kinds"]

    # -- 边界：含 video/audio 的原子清单不含这两个类 -----------------------
    def test_video_excluded_from_common_and_alternatives(self):
        kinds = self.checklist(["state", "video", "image"],
                               anyof=[["video", "state"], ["source", "code"]])
        self.assertEqual(kinds["common"], ["image", "state"])
        self.assertEqual(kinds["alternatives"], [["state"], ["code", "source"]])
        self.assertNotIn("video", kinds["common"])
        self.assertTrue(all("video" not in route
                            for route in kinds["alternatives"]))

    def test_audio_excluded_from_common(self):
        kinds = self.checklist(["state", "audio", "event"])
        self.assertEqual(kinds["common"], ["event", "state"])
        self.assertNotIn("audio", kinds["common"])

    def test_video_and_audio_both_excluded(self):
        kinds = self.checklist(["video", "audio", "image"])
        self.assertEqual(kinds["common"], ["image"])

    def test_video_only_route_yields_empty_alternative_line(self):
        kinds = self.checklist(["state"], anyof=[["video"], ["audio", "image"]])
        self.assertEqual(kinds["alternatives"], [[], ["image"]])

    def test_video_only_contract_yields_empty_common_but_keeps_video_rule(self):
        snap = self.snapshot(self.spec(["video"]), "atom-1", "case-x")
        self.assertEqual(snap["mandatory_evidence_kinds"]["common"], [])
        # video 义务本身不减：video_pass_requirement 块原样在场（>=2 image 引用）
        self.assertIn("video_pass_requirement", snap)
        self.assertIn(">=2 image references", snap["video_pass_requirement"])

    # -- 其余类保持 mandatory --------------------------------------------
    def test_supported_kinds_all_stay_mandatory(self):
        self.assertEqual(self.checklist(["state", "image", "event", "source",
                                         "code"])["common"],
                         ["code", "event", "image", "source", "state"])

    def test_geometry_hud_console_stay_mandatory(self):
        self.assertEqual(self.checklist(["geometry", "hud", "console",
                                         "state"])["common"],
                         ["console", "geometry", "hud", "state"])

    # -- notice 文本 -------------------------------------------------------
    def test_notice_explains_exclusion_and_drops_wrong_video_modality(self):
        notice = self.checklist(["video", "audio", "state"])["notice"]
        self.assertIn("'video' and 'audio' are never in these lists", notice)
        self.assertIn("video_pass_requirement block", notice)
        self.assertNotIn("video = the judged timestamped rendered frame "
                         "sequence", notice)   # 旧的错误模态指令已删除
        self.assertIn("EVERY mandatory kind", notice)          # 主指令保留
        self.assertIn("events[].screenshot", notice)
        self.assertIn("'code' kind entry", notice)

    # -- 纯增量：除清单块外与未打补丁的 actor 完全一致 --------------------
    def test_patch_changes_only_the_checklist_block(self):
        spec = self.spec(["state", "video", "audio", "source"],
                         anyof=[["video", "event"], ["image"]])
        patched = self.snapshot(spec, "atom-1", "case-x")
        base = self.base_snapshot(spec, "atom-1", "case-x")
        self.assertEqual(set(patched), set(base))
        for key in patched:
            if key != "mandatory_evidence_kinds":
                self.assertEqual(patched[key], base[key], key)
        self.assertEqual(patched["mandatory_evidence_kinds"]["common"],
                         ["source", "state"])
        self.assertEqual(base["mandatory_evidence_kinds"]["common"],
                         ["audio", "source", "state", "video"])

    def test_unpatched_actor_still_lists_video_audio(self):
        # 负侧对照（翻转证明）：冻结 actor 的旧行为确把两类列为 mandatory，
        # 行为差量恰好来自本补丁。
        base = self.base_snapshot(self.spec(["video", "audio", "state"]),
                                  "atom-1", "case-x")
        self.assertEqual(base["mandatory_evidence_kinds"]["common"],
                         ["audio", "state", "video"])


if __name__ == "__main__":
    unittest.main()
