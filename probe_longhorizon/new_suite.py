"""new_suite.py — 造题脚手架：生成一道能直接通过 lint 的最小 change 题骨架。

造题从这里开始，不用手抄 lane_dodger_3d：

    .venv/bin/python probe_longhorizon/new_suite.py --suite my_task --name "My Task"

生成 benchmarks/<my_task>/：
  suite.json              4 轮 change 题骨架（build → add → remove+modify → add），
                          判据/字段/变更轮的接线全部合法，生成即过 task_admission
  golden/cp1..cp4_index.html  每轮一份可玩的 oracle 实现，与骨架判据自洽——
                          生成后可直接跑 golden_replay 看全绿长什么样
  README.md               接下来改哪里的指引

骨架本身是教学实例（3D 方块：WASD 移动 → 加金币 → 撤金币+提速 → 加暂停），
把里面的题材、判据、数值全部换成你自己的设计即可。设计规范见
probe_longhorizon/TASK_ONBOARDING.md（人话版）与 TASK_AUTHORING_GUIDE.md（方法论）。

安全：目录已存在直接拒绝，不会覆盖任何已有题。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "benchmarks"

SUITE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")

# ---------------------------------------------------------------------------
# suite.json 骨架
#
# 设计要点（同时也是教学点）：
# - 4 轮：c1 build / c2 add / c3 remove+modify / c4 add，含一个 remove（推荐每题至少一个）
# - 全部判据 deterministic、带非空 setup（行为驱动占比 100%，协议底线 50%，指南要求 70%）
# - 无 op == 精确值断言；sampling=delta 必须配 delta 系算子（delta_gt/delta_le/increases），
#   普通比较算子（> 等）不认识 (before, after) 二元组，会得 UNVERIFIED evaluation_inconclusive
# - 断言阈值（5 / 12 / 0.5）对应需求文本里钉死的速度（5 米/秒 → 8 米/秒）
# - c3 撤字段（score/coins_left 自动 absent 检查）+ 行为级 absence_assertions，双份缺席证据
# - c3 同轮 replace wasd_movement：阈值 5 → 12，旧 golden 在新判据下必挂（交叉判别成立）
# ---------------------------------------------------------------------------

SYSTEM_CONSTRAINTS = """MANDATORY RULES:
1. three.js r185 via importmap only — no CDN, no internet: {"imports": {"three": "/assets/_shared/three/build/three.module.min.js", "three/addons/": "/assets/_shared/three/jsm/"}}
2. INPUT LISTENING CONTRACT: all keyboard and mouse listeners MUST be attached to window (not canvas, not document.body).
3. Expose window.__arena_state — reassign it to a fresh plain object literal every frame (no mutate-in-place, no defineProperty/Proxy/getters on it or any of its fields).
4. Immediately playable on load. No randomness anywhere (no Math.random): every spawn time, position and parameter is fixed by the requirements below.
5. Write a complete, working implementation in a single index.html."""


def _criterion(cid, description, check_type, hint, assertions):
    return {"id": cid, "description": description, "check_type": check_type,
            "verification_hint": hint, "assertions": assertions}


def build_suite(suite_id: str, name: str) -> dict:
    movement_v1 = _criterion(
        "wasd_movement",
        "Player cube moves with WASD keys at the base speed stated in the requirements.",
        "input_response",
        "Hold W and verify distance_total grows.",
        [{"id": "w_moves_player", "mode": "deterministic",
          "setup": [{"type": "hold_key", "key": "KeyW", "ms": 2000}],
          "field": "distance_total", "op": "delta_gt", "value": 5, "sampling": "delta"}])
    movement_v2 = _criterion(
        "wasd_movement",
        "Player cube moves with WASD keys at the increased speed stated in the requirements.",
        "input_response",
        "Hold W and verify distance_total grows faster than before.",
        [{"id": "w_moves_player", "mode": "deterministic",
          "setup": [{"type": "hold_key", "key": "KeyW", "ms": 2000}],
          "field": "distance_total", "op": "delta_gt", "value": 12, "sampling": "delta"}])

    return {
        "name": name,
        "description": "Scaffold change-suite: replace this with your own game concept.",
        "version": "1.0",
        "system_constraints": SYSTEM_CONSTRAINTS,
        "prompts": [{
            "id": suite_id,
            "text": "Build a minimal 3D game on the vendored three.js r185 stack "
                    "(pure primitives, no GLB needed). Reassign window.__arena_state "
                    "to a fresh plain object every frame, carrying exactly the fields "
                    "of the state contract below.",
            "difficulty": "easy",
            "tags": ["scaffold"],
            "state_schema": {
                "scene_ready": "true once the first frame has rendered",
                "distance_total": "total metres the player cube has moved, starts at 0",
                "speed_ms": "current movement speed in metres per second",
                "score": "points from collected coins",
                "coins_left": "coins remaining in the arena",
                "paused": "true while the game is paused",
            },
            "criteria": [
                _criterion(
                    "scene_boots",
                    "Scene renders immediately on load without any user interaction.",
                    "scene_graph",
                    "Wait briefly, verify scene_ready becomes true.",
                    [{"id": "ready_after_boot", "mode": "deterministic",
                      "setup": [{"type": "wait", "ms": 500}],
                      "field": "scene_ready", "op": "is_true", "value": None,
                      "sampling": "final"}]),
                movement_v1,
                _criterion(
                    "coin_collect",
                    "A coin sits ahead of the player; moving into it awards the points "
                    "stated in the requirements.",
                    "state_change",
                    "Hold W to run into the coin, verify score increases.",
                    [{"id": "score_on_pickup", "mode": "deterministic",
                      "setup": [{"type": "hold_key", "key": "KeyW", "ms": 3000}],
                      "field": "score", "op": "increases", "value": None,
                      "sampling": "delta"}]),
                _criterion(
                    "pause_system",
                    "P toggles pause; while paused the player cannot move.",
                    "input_response",
                    "Press P, hold W, verify distance_total stays flat.",
                    [{"id": "no_motion_while_paused", "mode": "deterministic",
                      "setup": [{"type": "press_key", "key": "KeyP"},
                                {"type": "hold_key", "key": "KeyW", "ms": 1500}],
                      "field": "distance_total", "op": "delta_le", "value": 0.5,
                      "sampling": "delta"}]),
            ],
            "changes": [
                {"id": "c1_build", "type": "build",
                 "message": "给我做一个 3D 小游戏：场地中央一个玩家方块，WASD 移动，"
                            "移动速度 5 米/秒，页面打开就能玩。键盘监听必须挂在 window 上。"
                            "不许有任何随机。",
                 "state_fields_introduced": ["scene_ready", "distance_total", "speed_ms"],
                 "criteria_introduced": ["scene_boots", "wasd_movement"],
                 "assets": []},
                {"id": "c2_add_coin", "type": "add",
                 "message": "不错。在玩家正前方 7 米处放一个金币，碰到加 10 分，"
                            "金币碰到后消失。其余功能保持不变。",
                 "state_fields_introduced": ["score", "coins_left"],
                 "criteria_introduced": ["coin_collect"]},
                {"id": "c3_remove_coin", "type": "remove",
                 "message": "金币系统没意思，整个去掉，相关的状态字段也删掉，不许留死代码。"
                            "另外移动太慢了，速度从 5 改成 8 米/秒。其余功能保持不变。",
                 "criteria_retired": ["coin_collect"],
                 "state_fields_retired": ["score", "coins_left"],
                 "criteria_replaced": {"wasd_movement": movement_v2},
                 "absence_assertions": [
                     {"id": "no_coin_behavior", "mode": "agent",
                      "setup": [{"type": "agent_action",
                                 "goal": "hold W for a few seconds and verify there is no "
                                         "coin anywhere in the scene and no score counter "
                                         "increases"}],
                      "field": None, "op": None, "value": None, "sampling": "final"}]},
                {"id": "c4_add_pause", "type": "add",
                 "message": "加个暂停功能：按 P 暂停，暂停时方块不能动；再按 P 继续。"
                            "其余功能保持不变。",
                 "state_fields_introduced": ["paused"],
                 "criteria_introduced": ["pause_system"]},
            ],
        }],
        "difficulty_tier": "easy",
        "difficulty_tier_basis": "scaffold: single-mechanic teaching example",
        # counted_in_116=false：题库配比对表不把这个草稿算进 116 目标；
        # 题造完过审后改成 true（仅 role=task 允许 true）。
        "taxonomy": {"category": "G6", "change_profile": "L4", "input_mode": "K",
                     "difficulty_target": "easy", "role": "task", "counted_in_116": False},
    }


# ---------------------------------------------------------------------------
# golden 模板：一个自包含的三.js 小场景，按 checkpoint 累积演化
#   cp1 = c1（移动 5 m/s）
#   cp2 = c1+c2（+金币）
#   cp3 = c1+c2+c3（-金币，速度 8）
#   cp4 = 全部（+暂停）
# ---------------------------------------------------------------------------

_HEAD = """<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>{title}</title>
<style>*{{margin:0}}body{{overflow:hidden;background:#0b0e17}}
#hud{{position:fixed;top:10px;left:12px;color:#ecf0f1;font:16px monospace;white-space:pre;pointer-events:none}}</style>
<script type="importmap">
{{"imports": {{"three": "/assets/_shared/three/build/three.module.min.js",
             "three/addons/": "/assets/_shared/three/jsm/"}}}}
</script>
</head><body>
<div id="hud"></div>
<script type="module">
import * as THREE from 'three';

// ============================================================================
// {cp} oracle — scaffold golden. 教学要点：
//   - 键盘监听挂在 window（INPUT LISTENING CONTRACT）
//   - window.__arena_state 每帧重赋为新的 plain object literal（不是 mutate 旧对象）
//   - 无 Math.random：一切位置、速度、参数都钉死在代码里
// ============================================================================

const SPEED = {speed};              // 需求钉死的移动速度 (m/s)
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x0b0e17);
const camera = new THREE.PerspectiveCamera(60, innerWidth / innerHeight, 0.1, 200);
camera.position.set(0, 6, 8);
camera.lookAt(0, 0, -4);
const renderer = new THREE.WebGLRenderer({{ antialias: true }});
renderer.setSize(innerWidth, innerHeight);
document.body.appendChild(renderer.domElement);
scene.add(new THREE.AmbientLight(0xffffff, 0.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.2);
sun.position.set(5, 10, 5);
scene.add(sun);
const ground = new THREE.Mesh(
  new THREE.PlaneGeometry(60, 60),
  new THREE.MeshStandardMaterial({{ color: 0x1c2233 }}));
ground.rotation.x = -Math.PI / 2;
scene.add(ground);
scene.add(new THREE.GridHelper(60, 30, 0x334, 0x223));

const player = new THREE.Mesh(
  new THREE.BoxGeometry(1, 1, 1),
  new THREE.MeshStandardMaterial({{ color: 0x4fc3f7 }}));
player.position.set(0, 0.5, 0);
scene.add(player);
"""

_COIN = """
// --- c2 金币系统：正前方 7 米一个金币，碰到 +10 分 ----------------------------
const coin = new THREE.Mesh(
  new THREE.TorusGeometry(0.4, 0.15, 12, 24),
  new THREE.MeshStandardMaterial({ color: 0xffd54f, emissive: 0x554400 }));
coin.position.set(0, 0.8, -7);
scene.add(coin);
let score = 0;
let coinsLeft = 1;
"""

_PAUSE = """
// --- c4 暂停系统：P 切换暂停，暂停时世界冻结 -----------------------------------
let paused = false;
addEventListener('keydown', (e) => {
  if (e.code === 'KeyP') paused = !paused;
});
"""

_TAIL = """
// --- 输入（挂在 window，契约要求） ---------------------------------------------
const keys = {{}};
addEventListener('keydown', (e) => {{ keys[e.code] = true; }});
addEventListener('keyup',   (e) => {{ keys[e.code] = false; }});

let distanceTotal = 0;
let booted = false;
const clock = new THREE.Clock();

function tick() {{
  requestAnimationFrame(tick);
  const dt = Math.min(clock.getDelta(), 0.05);
  {frozen_guard}
  // WASD 移动：W 沿 -z 前进，delta 累加真实位移
  const mx = (keys.KeyD ? 1 : 0) - (keys.KeyA ? 1 : 0);
  const mz = (keys.KeyS ? 1 : 0) - (keys.KeyW ? 1 : 0);
  if (mx || mz) {{
    const len = Math.hypot(mx, mz);
    const step = SPEED * dt;
    player.position.x += (mx / len) * step;
    player.position.z += (mz / len) * step;
    distanceTotal += step;
  }}
  {coin_tick}
  renderer.render(scene, camera);
  booted = true;
  // __arena_state：每帧重赋为新的 plain object literal
  window.__arena_state = {{
    scene_ready: booted,
    distance_total: Math.round(distanceTotal * 1000) / 1000,
    speed_ms: SPEED,{state_extra}
  }};
}}
tick();
</script></body></html>
"""

_COIN_TICK = """  if (coinsLeft > 0) {
    coin.rotation.y += dt * 2;
    if (Math.abs(player.position.x - coin.position.x) < 0.9 &&
        Math.abs(player.position.z - coin.position.z) < 0.9) {
      coinsLeft = 0;
      score += 10;
      scene.remove(coin);
    }
  }
"""

_COIN_STATE = """
    score,
    coins_left: coinsLeft,"""

_PAUSED_STATE = """
    paused,"""


def golden_html(cp: int) -> str:
    has_coin = cp == 2
    has_pause = cp == 4
    speed = 5 if cp <= 2 else 8
    frozen_guard = "if (paused) { renderer.render(scene, camera); return; }" if has_pause \
        else ""
    state_extra = ""
    if has_coin:
        state_extra += _COIN_STATE
    if has_pause:
        state_extra += _PAUSED_STATE
    body = _HEAD.format(title=f"Scaffold golden cp{cp}", cp=f"cp{cp}", speed=speed)
    if has_coin:
        body += _COIN
    if has_pause:
        body += _PAUSE
    body += _TAIL.format(frozen_guard=frozen_guard,
                         coin_tick=_COIN_TICK if has_coin else "",
                         state_extra=state_extra)
    return body


_README = """# {suite_id} — 造题脚手架

由 `probe_longhorizon/new_suite.py` 生成的最小 change 题骨架（4 轮：
build → add → remove+modify → add），生成即通过 `task_admission` lint，
golden 与判据自洽，可直接跑 `golden_replay` 看全绿示例。

## 接下来

1. 读 `probe_longhorizon/TASK_ONBOARDING.md`（人话版流程）与
   `TASK_AUTHORING_GUIDE.md`（设计方法论）。
2. 把 suite.json 里的题材、state_schema、criteria、changes 全部换成你的设计；
   骨架的接线方式（判据恰好引入一次、remove 双份缺席证据、replace 同 id 整条替换）保持不变。
3. 重写 golden/cpK_index.html 为你题目的真实 oracle（每轮一份）。
   也可以把 probe_longhorizon/AUTO_ADMIT_PROMPT.md + 一段设计意图交给 coding agent 自动写。
4. 一条命令跑准入链：.venv/bin/python probe_longhorizon/admit_chain.py --suite {suite_id}
   （门 1–4 全绿后，按提示完成人审签字）。
5. 过审后把 suite.json 里 taxonomy.counted_in_116 改成 true。
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="生成一道最小 change 题骨架（造题从这里开始）")
    ap.add_argument("--suite", required=True, help="suite id（小写字母/数字/下划线，也是目录名）")
    ap.add_argument("--name", help="展示名，默认用 suite id")
    args = ap.parse_args()

    if not SUITE_ID_RE.match(args.suite):
        print(f"suite id 非法: {args.suite!r}（需匹配 {SUITE_ID_RE.pattern}）")
        return 1
    dest = BENCH / args.suite
    if dest.exists():
        print(f"拒绝覆盖：{dest} 已存在。换个名字，或先确认它不是别人的题。")
        return 1

    (dest / "golden").mkdir(parents=True)
    suite = build_suite(args.suite, args.name or args.suite)
    (dest / "suite.json").write_text(
        json.dumps(suite, ensure_ascii=False, indent=2) + "\n")
    for cp in range(1, 5):
        (dest / "golden" / f"cp{cp}_index.html").write_text(golden_html(cp))
    (dest / "README.md").write_text(_README.format(suite_id=args.suite))

    print(f"已生成 {dest}/（suite.json + golden/cp1..cp4 + README.md）")
    print("\n下一步：")
    print(f"  .venv/bin/python probe_longhorizon/admit_chain.py --suite {args.suite}")
    print("  # 准入链门 1–4 一键跑完，挂了自动停在坏的那道门并给诊断")
    print(f"  然后打开 http://localhost:8400 的 Benchmarks 标签页就能看到这题")
    return 0


if __name__ == "__main__":
    sys.exit(main())
