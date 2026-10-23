"""Two real artifact validations, through the same folder API as the UI.

No game generation. Criteria below are selected human rubric requirements, not
handwritten game adapters. Every adapter is built and reviewed by the configured LLM.
"""
import argparse
import asyncio
import json
from pathlib import Path

import httpx


def cases(root: Path):
    requiem = json.loads(Path("data/requiem-cp7-criteria.json").read_text(encoding="utf-8"))
    # Local behavioral requirements. E2E completion is a different human rubric and
    # deliberately not claimed by this harness validation experiment.
    selected = [c for c in requiem if c["id"] in {"cp7_4", "cp7_7"}]
    for c in selected:
        c["verification_hint"] += (
            " 本次使用局部场景评测：允许准备前置状态，但必须保留跨阈值/死亡的真实最后一次攻击，"
            "不得直接写入转阶段、无敌或胜利结果。此项不证明正常入口全流程可达。")
    return [
        {"root": str(root / "3drpg_地下挽歌（难度要求不达标）"),
         "entries": ["cursor_opus_5/cp7/index.html"], "criteria": selected,
         "display_title": "Scene harness 验证 · 地下挽歌 CP7",
         "prompt": "Evaluate the selected original CP7 local Boss requirements; do not apply later-round changes."},
        {"root": str(root / "cloud_carnival_kart_3d_副本"),
         "entries": ["kimi_k3/rounds/cp1/index.html"],
         "criteria": [
             {"id": "c1_start", "description": "待命时赛车静止、计时不走；Enter 后开始比赛并响应驾驶输入。", "check_type": "interaction"},
             {"id": "c1_finish", "description": "完成第二圈后进入 Finished，停止接受驾驶输入，计时冻结并显示完成时间。", "check_type": "interaction",
              "verification_hint": "可准备第二圈最后检查点之后、终点线之前的一致状态；必须正常驾驶跨过终点线，不能直接写完成圈数或 Finished。此局部测试不证明完整两圈路线可达。"},
             {"id": "c1_reset", "description": "任意时刻按 R 重置整场比赛：赛车静止返回起点、清空圈数和计时，再次按 Enter 才能驾驶。", "check_type": "interaction"}],
         "display_title": "Scene harness 验证 · Cloud Carnival Kart CP1",
         "prompt": (root / "cloud_carnival_kart_3d_副本/prompts/c1_model_input.md").read_text(encoding="utf-8")},
    ]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8430")
    parser.add_argument("--root", type=Path, default=Path("C:/Github/3dgamebench_tasks/Built_Games"))
    parser.add_argument("--harness", default="codex+gpt-6-astra")
    parser.add_argument("--progress-harness", help="Adapter generation/review harness; defaults to --harness")
    parser.add_argument("--case", type=int, choices=[0, 1])
    parser.add_argument("--full-requiem", action="store_true",
                        help="Evaluate all nine original CP7 rubrics, including natural E2E play")
    parser.add_argument("--output", type=Path, default=Path("data/scene-validation-tasks.json"))
    args = parser.parse_args()
    submitted = []
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        payloads = cases(args.root)
        if args.full_requiem:
            payloads = [payloads[0]]
            payloads[0].update(
                criteria=json.loads(Path("data/requiem-cp7-criteria.json").read_text(encoding="utf-8")),
                display_title="地下挽歌 CP7 · 完整9项场景评测",
                prompt=("Evaluate ALL nine original CP7 human rubrics, not later-round changes. "
                        "cp7_1 and cp7_9 require natural browser-input progression from the initial game; "
                        "do not prepare their position, health, inventory, enemies, gate, Boss or outcome. "
                        "For local combat rubrics cp7_2 through cp7_8, consistent source-derived preconditions "
                        "are allowed, but never write the transition or result being tested. Preserve the "
                        "full human rubric and all numerical, visual, collision and reset subclaims. "
                        "Record videos and ordered screenshot/state evidence. Valid CUA inability is "
                        "UNDISCOVER; evaluator-generated errors invalidate the attempt and require retry."))
        for i, body in enumerate(payloads):
            if args.case is not None and i != args.case:
                continue
            body.update(scene_harness=True, record_video=True,
                        progress_harness=args.progress_harness,
                        judge_harness=args.harness, judge_model=args.harness, judge_timeout=900)
            response = await client.post(args.url + "/api/folder-eval", json=body)
            response.raise_for_status()
            task = response.json()
            submitted.append({"task_id": task["id"], "title": body["display_title"],
                              "run_id": task["runs"][0]["id"], "criteria": body["criteria"]})
            args.output.write_text(json.dumps(submitted, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(submitted[-1], ensure_ascii=True), flush=True)
    args.output.write_text(json.dumps(submitted, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
