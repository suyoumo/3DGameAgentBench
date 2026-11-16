#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_verify_configs.py — verify_configs.py 负向/正向自测（离线、临时目录、零网络）。

构造合成 workspace：
  good  —— 六项核验全部通过的基线
  bad   —— 六类故意偏差（C1 模型回显不一致、C2 同模型多端点、C3 judgment 携带
           temperature、C4 workspace 内评测器指纹分裂、C5 r1/r2 配置分裂、
           C6 batch.specifications 与规格文件不符）
断言工具对 bad 逐项告警、对 good 零新 warn；并断言已知差异表能把指定 warn 标注为
已知合理且不改其余。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "verify_configs.py")

ENDPOINT_A = "a" * 64
ENDPOINT_B = "b" * 64
GEN_SENT = {
    "max_tokens": 32768,
    "thinking": {"type": "adaptive"},
    "stream": False,
    "output_config": {"effort": "high"},
}


def write_invocation(ws, parent, inv_id, *, name, model, echo=None, endpoint=ENDPOINT_A,
                     transport="t", sent=None, status="completed", with_api=True,
                     actual_model=False):
    inv_dir = os.path.join(ws, parent, "invocations", inv_id)
    os.makedirs(inv_dir, exist_ok=True)
    process = {
        "schema": "judge-invocation/v1",
        "invocation_id": inv_id,
        "name": name,
        "transport": transport,
        "model": model,
        "endpoint_sha256": endpoint,
        "status": status,
        "request_parameters": {
            "source": "api_request",
            "sent": sent if sent is not None else GEN_SENT,
        },
    }
    if actual_model or echo is not None:
        process["actual_model"] = echo if echo is not None else model
    with open(os.path.join(inv_dir, "process.json"), "w") as fh:
        json.dump(process, fh)
    request = {"model": model, "messages": [], "system": "s"}
    request.update(sent if sent is not None else GEN_SENT)
    with open(os.path.join(inv_dir, "request.json"), "w") as fh:
        json.dump(request, fh)
    if with_api:
        with open(os.path.join(inv_dir, "api-response.json"), "w") as fh:
            json.dump({"model": echo if echo is not None else model, "content": []}, fh)
    return inv_dir


def write_frozen_parent(ws, parent, *, task_id, spec_sha, evaluator_code="e" * 64,
                        manifest="m" * 64):
    d = os.path.join(ws, parent)
    os.makedirs(d, exist_ok=True)
    doc = {
        "batch": {
            "manifest_sha256": manifest,
            "driver_sha256": "d" * 64,
            "judgment_runner_sha256": "r" * 64,
            "judgment_migration_sha256": "g" * 64,
            "evaluator_code_sha256": evaluator_code,
            "specifications": {task_id: spec_sha},
        },
        "task": {"id": task_id, "specification": None},
        "parent_id": "H01",
        "specification_sha256": "f" * 64,
    }
    with open(os.path.join(d, "frozen-parent.json"), "w") as fh:
        json.dump(doc, fh)


class VerifierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cfgver-test-")
        root = cls.tmp
        # ---- good workspace ----
        good = os.path.join(root, "output-good-v1")
        write_invocation(good, "T001", "i1", name="judgment-0001-r1-a1",
                         model="glm-5.3-flashx")
        write_invocation(good, "T001", "i2", name="judgment-0001-r2-a1",
                         model="glm-5.3-flashx")
        # 规格文件真实 sha 供 good workspace 钉扎
        spec_dir = os.path.join(root, "specifications")
        os.makedirs(spec_dir, exist_ok=True)
        spec_bytes = b'{"module": "rubric_decomposition", "version": "9.9.9"}'
        spec_file = os.path.join(spec_dir, "T001.json")
        with open(spec_file, "wb") as fh:
            fh.write(spec_bytes)
        import hashlib
        spec_real_sha = hashlib.sha256(spec_bytes).hexdigest()
        write_frozen_parent(good, "T001", task_id="T001", spec_sha=spec_real_sha)
        # ---- bad workspace ----
        bad = os.path.join(root, "output-bad-v1")
        # C1: 回显不一致
        write_invocation(bad, "T001", "b1", name="judgment-0001-r1-a1",
                         model="glm-5.3-flashx", echo="glm-other")
        # C2: 同模型两个端点（同 transport）
        write_invocation(bad, "T001", "b2", name="judgment-0002-r1-a1",
                         model="glm-5.3-flashx", endpoint=ENDPOINT_B)
        # C3: judgment 携带 temperature
        write_invocation(bad, "T001", "b3", name="judgment-0003-r1-a1",
                         model="glm-5.3-flashx",
                         sent={**GEN_SENT, "temperature": 0.7})
        # C5: 同槽位 r2 配置分裂（模型不同）
        write_invocation(bad, "T001", "b4", name="judgment-0003-r2-a1",
                         model="glm-5.3-flashx",
                         sent={**GEN_SENT, "temperature": 0.7})
        write_invocation(bad, "T001", "b5", name="judgment-0004-r1-a1",
                         model="step-5-preview")
        write_invocation(bad, "T001", "b6", name="judgment-0004-r2-a1",
                         model="step-5-preview", endpoint=ENDPOINT_B)
        # C4: 两个 parent 的 evaluator 指纹不同
        write_frozen_parent(bad, "T001", task_id="T001", spec_sha="1" * 64,
                            evaluator_code="e" * 64)
        write_frozen_parent(bad, "T002", task_id="T002", spec_sha="2" * 64,
                            evaluator_code="X" * 64)
        write_invocation(bad, "T002", "b7", name="judgment-0001-r1-a1",
                         model="step-5-preview")
        # C6: T002 的 spec 文件内容与 batch sha 不符（good 的 T001 保持真实 sha）
        with open(os.path.join(root, "specifications", "T002.json"), "w") as fh:
            fh.write('{"module": "x"}')  # sha 不会等于 "2"*64
        cls.root = root
        cls.good = good
        cls.bad = bad

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_tool(self, out_name, extra=()):
        out = os.path.join(self.tmp, out_name)
        cmd = [sys.executable, "-I", TOOL,
               "--workspace", self.good, "--workspace", self.bad,
               "--spec-dir", os.path.join(self.tmp, "specifications"),
               "--out", out] + list(extra)
        proc = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        with open(os.path.join(out, "report.json")) as fh:
            return json.load(fh)

    def test_six_checks_fire_on_bad(self):
        report = self.run_tool("out-bad")
        codes = {(f["check"], f["code"]) for f in report["findings"]}
        for expected in [
            ("model_echo", "MODEL_MISMATCH"),
            ("endpoint", "ENDPOINT_UNEXPECTED") if False else ("endpoint", "ENDPOINT_SPLIT"),
            ("sent_parameters", "SAMPLING_PARAM_SENT"),
            ("evaluator", "EVALUATOR_SPLIT"),
            ("r1_r2", "R1R2_CONFIG_SPLIT"),
            ("spec_sha256", "SPEC_FILE_MISMATCH"),
        ]:
            self.assertIn(expected, codes, f"缺少 {expected}; got {sorted(codes)}")
        good_ws_warns = [f for f in report["findings"]
                         if f["workspace"] == "output-good-v1"
                         and f["severity"] == "warn"]
        self.assertEqual(good_ws_warns, [])
        stats = report["stats"]
        self.assertEqual(stats["invocations"], 9)
        self.assertEqual(stats["warn_new"] > 0, True)

    def test_expect_pins_and_known_annotations(self):
        expect = {
            "schema": "config-verifier-expectations/v1",
            "lineage_defaults": {
                "glm": {
                    "models": ["glm-5.3-flashx"],
                    "endpoint_sha256": [ENDPOINT_A],
                    "generation_parameters": {
                        "max_tokens": 32768, "stream": False,
                        "temperature": None,
                    },
                },
            },
        }
        expect_path = os.path.join(self.tmp, "expect.json")
        with open(expect_path, "w") as fh:
            json.dump(expect, fh)
        known = [{"code": "PARAM_MUST_BE_ABSENT", "workspace": "output-bad-v1",
                  "reason": "测试用已知差异"}]
        known_path = os.path.join(self.tmp, "known.json")
        with open(known_path, "w") as fh:
            json.dump(known, fh)
        report = self.run_tool("out-pinned",
                               ("--expect", expect_path, "--known", known_path))
        # 期望 temperature=None（必须不发），bad ws 实发 0.7 → PARAM_MUST_BE_ABSENT
        absent = [f for f in report["findings"]
                  if f["code"] == "PARAM_MUST_BE_ABSENT"]
        self.assertTrue(absent)
        self.assertTrue(all(f.get("known_reasonable") for f in absent))
        self.assertTrue(all(f.get("known_reason") == "测试用已知差异"
                            for f in absent))
        # 期望中未覆盖的采样参数仍触发通用 SAMPLING_PARAM_SENT（未被误标）
        sampling = [f for f in report["findings"]
                    if f["code"] == "SAMPLING_PARAM_SENT"]
        self.assertTrue(all(not f.get("known_reasonable") for f in sampling))
        # 其余 warn 不被误标
        others = [f for f in report["findings"]
                  if f.get("severity") == "warn" and not f.get("known_reasonable")]
        self.assertTrue(any(f["code"] == "MODEL_MISMATCH" for f in others))
        # 期望端点钉扎：ENDPOINT_B 触发 UNEXPECTED
        codes = {(f["check"], f["code"]) for f in report["findings"]}
        self.assertIn(("endpoint", "ENDPOINT_UNEXPECTED"), codes)
        self.assertIn(("sent_parameters", "PARAM_MUST_BE_ABSENT"), codes)
        # markdown 已生成
        md = os.path.join(self.tmp, "out-pinned", "report.md")
        self.assertTrue(os.path.exists(md))
        with open(md) as fh:
            text = fh.read()
        self.assertIn("已知合理", text)
        self.assertIn("C6", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
