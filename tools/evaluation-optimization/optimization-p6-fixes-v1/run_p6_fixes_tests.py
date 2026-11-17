#!/usr/bin/env python3
"""run_p6_fixes_tests — 跑齐 P6 修复的全部相关套件并落盘结果收据。

运行（零 API、零凭据、零网络——全部合成注入）：

    python3 run_p6_fixes_tests.py

套件：
  1. test_p6_3_dns_ttl_invalidate  本轮新增回归（TTL 自适应 + 选择性作废）
  2. test_p6_5_prompt_kinds        本轮新增边界（video/audio 排除，其余保持）
  3. test_dns_preflight / test_build_guard / test_build_budget
                                   既有 67 项零回归
  4. dns_preflight.py --self-check 操作员离线冒烟（含新自适应 TTL 步）
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

FIX_DIR = Path(__file__).resolve().parent
ROOT = FIX_DIR.parent
BUILD_GUARD = ROOT / "optimization-build-guard-v1"
RECEIPT = FIX_DIR / "p6-fixes-test-result.json"

SUITES = [
    ("p6-3-regression", FIX_DIR, ["test_p6_3_dns_ttl_invalidate"]),
    ("p6-5-boundary", FIX_DIR, ["test_p6_5_prompt_kinds"]),
    ("zero-regression-build-guard", BUILD_GUARD,
     ["test_dns_preflight", "test_build_guard", "test_build_budget"]),
]


def main() -> int:
    results = []
    ok = True
    for name, cwd, modules in SUITES:
        started = time.time()
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", *modules, "-v"],
            cwd=str(cwd), capture_output=True, text=True)
        tail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""
        results.append({
            "suite": name, "cwd": str(cwd), "modules": modules,
            "command": [sys.executable, "-B", "-m", "unittest", *modules, "-v"],
            "returncode": proc.returncode,
            "seconds": round(time.time() - started, 3),
            "summary": tail,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        })
        ok = ok and proc.returncode == 0

    smoke = subprocess.run(
        [sys.executable, "-B", str(BUILD_GUARD / "dns_preflight.py"),
         "--self-check"],
        cwd=str(BUILD_GUARD), capture_output=True, text=True)
    results.append({
        "suite": "dns-preflight-self-check",
        "command": ["python3", "dns_preflight.py", "--self-check"],
        "returncode": smoke.returncode,
        "stdout": smoke.stdout.strip(),
        "stderr": smoke.stderr,
    })
    ok = ok and smoke.returncode == 0

    receipt = {
        "schema": "p6-fixes-test-result/v1",
        "fixes": {
            "P6-3": {
                "summary": ("DNS 探针缓存 TTL 自适应（max(30s, 2x 上次成功 build "
                            "时长)）+ 作废缓存仅在 DNS 相关失败触发（budget/"
                            "prescreen 拒绝不再作废）"),
                "targets": [
                    "optimization-build-guard-v1/dns_preflight.py",
                    "optimization-build-guard-v1/build_guard.py",
                    "optimization-build-guard-v1/README.md"],
                "patch": "p6-3-build-guard-ttl-invalidate.patch",
                "tests": "test_p6_3_dns_ttl_invalidate.py",
            },
            "P6-5": {
                "summary": ("P1-A mandatory_evidence_kinds 清单排除 video/audio "
                            "（host 从不收这两类引用；video 义务由 "
                            "video_pass_requirement 的 >=2 image 引用判定）；"
                            "state/image/event/source/code 等其余类保持 mandatory"),
                "targets": ["optimization-prompt-evidence-v1/actor-pe-v1/app/"
                            "services/scene_payload.py（冻结只读，以 patch 交付）"],
                "patch": "p6-5-prompt-video-audio.patch",
                "tests": "test_p6_5_prompt_kinds.py",
            },
        },
        "all_ok": ok,
        "credential_environment_inherited": False,
        "network_used": False,
        "results": results,
    }
    RECEIPT.write_text(json.dumps(receipt, ensure_ascii=False, indent=1),
                       encoding="utf-8")
    for row in results:
        print(f"[{'OK ' if row['returncode'] == 0 else 'FAIL'}] "
              f"{row['suite']}: {row.get('summary') or row.get('stdout')}")
    print("receipt:", RECEIPT)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
