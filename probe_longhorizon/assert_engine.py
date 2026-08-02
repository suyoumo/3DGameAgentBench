"""assert_engine.py — Deterministic assertion executor (Phase 2 Task 2.1).

Executes assertions against a live Playwright page by:
0. Probing window.__arena_state integrity (STATE_INTEGRITY_JS) — accessor-property
   interception (the M1/M2/M3 cheat signature) FAILs the assertion before any sampling
1. Running setup actions (key hold/press, wait, click)
2. Sampling window.__arena_state per the sampling strategy
3. Evaluating the operator against the sampled value

Returns three-state verdict: PASS / FAIL / UNVERIFIED.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

STATE_READ_JS = "()=>{try{return JSON.parse(JSON.stringify(window.__arena_state||{}))}catch(e){return{}}}"
FPS_READ_JS = """()=>{
    return new Promise(resolve=>{
        let frames=0; const t0=performance.now();
        function tick(){frames++;if(performance.now()-t0<1000){requestAnimationFrame(tick)}else{resolve(frames)}}
        requestAnimationFrame(tick);
    })
}"""

# Mirror of app.services.judge.HOST_GL_JS. Which GL backend the browser actually got:
# an fps number is only attributable to the app when this is real hardware.
HOST_GL_JS = """() => {
  try {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl2') || c.getContext('webgl');
    if (!gl) return { available: false };
    const d = gl.getExtension('WEBGL_debug_renderer_info');
    const renderer = d ? gl.getParameter(d.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
    const r = String(renderer || '');
    const soft = /swiftshader|llvmpipe|software|angle \\(google/i.test(r);
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return { available: true, renderer: r, software: soft };
  } catch (e) { return { available: false, error: String(e).slice(0, 120) }; }
}"""


async def read_host_gl(page) -> dict:
    """Read the GL backend once. Cheap, but creates a throwaway WebGL context, so callers
    running several assertions on one page should read it once and pass it down."""
    try:
        return await asyncio.wait_for(page.evaluate(HOST_GL_JS), timeout=3.0) or {}
    except Exception:
        return {}


# 状态完整性探针（协议 §6.2）。
#
# 威胁模型：mutations.py 的 M1(freeze_state)/M2(scale_field)/M3(fake_telemetry) 三种遥测伪造
# 变异有一个共同签名——用 Object.defineProperty 把 window.__arena_state 重定义成带
# get/set 的存取器属性，在 setter 里篡改游戏上报的状态对象。被测模型要骗过确定性断言，
# 走的就是同一条路（真值在闭包里，上报值经存取器过滤）。
#
# 为什么正常游戏不会误报：契约要求游戏直接 `window.__arena_state = {...}` 赋值，这是普通
# 数据属性（descriptor 只有 value/writable/enumerable/configurable，无 get/set）；字段层级
# 同理——游戏代码用 obj.field = v 更新状态，没有理由给自己的遥测口装存取器。descriptor 上
# 出现 get/set 即视为伪造遥测，语义同 telemetry_mismatch（判 FAIL，不是 UNVERIFIED）。
#
# 已知局限：本探针调用页面realm的 Object.getOwnPropertyDescriptor，理论上可被更激进的作弊
# （改写内建函数本身）绕过；那属于另一类攻击面，由 LLM judge / 人审兜底，不在本探针范围。
STATE_INTEGRITY_JS = """(fieldPaths) => {
  const result = { tampered: false, kind: null, detail: null };
  try {
    // (a) window 级存取器：M1/M2/M3 的共同签名
    const wd = Object.getOwnPropertyDescriptor(window, '__arena_state');
    if (wd && (wd.get || wd.set)) {
      result.tampered = true;
      result.kind = 'window_accessor_intercept';
      result.detail = 'window.__arena_state is an accessor property (get/set defined)';
      return result;
    }
    // (b) 字段路径逐级存取器：拦截装得更深（只对被采样字段动手）的变体
    const state = window.__arena_state;
    if (state && typeof state === 'object') {
      for (const path of (fieldPaths || [])) {
        const parts = String(path).split('.');
        let obj = state;
        for (let i = 0; i < parts.length; i++) {
          if (!obj || typeof obj !== 'object') break;
          const d = Object.getOwnPropertyDescriptor(obj, parts[i]);
          if (d && (d.get || d.set)) {
            result.tampered = true;
            result.kind = 'field_accessor_intercept:' + path;
            result.detail = 'accessor at ' + parts.slice(0, i + 1).join('.');
            return result;
          }
          obj = obj[parts[i]];
        }
      }
    }
  } catch (e) {
    // 探针自身失败不冤判：交回 Python 侧按未检出处理，detail 留痕
    result.detail = 'probe_error: ' + String(e).slice(0, 120);
  }
  return result;
}"""


async def check_state_integrity(page, field_paths: list[str] | None = None) -> dict:
    """Probe window.__arena_state for accessor-property tampering (see STATE_INTEGRITY_JS).

    Returns {"tampered": bool, "kind": str|None, "detail": str|None}.
    Fails open (tampered=False) on probe error — an unmeasurable page must not earn a FAIL,
    same discipline as read_host_gl. Callers running several assertions on one page should
    probe once and pass the result down via run_assertion(integrity=...).
    """
    try:
        result = await asyncio.wait_for(
            page.evaluate(STATE_INTEGRITY_JS, field_paths or []), timeout=3.0)
        if not isinstance(result, dict):
            return {"tampered": False, "kind": None, "detail": "probe_returned_non_dict"}
        return {"tampered": bool(result.get("tampered")),
                "kind": result.get("kind"),
                "detail": result.get("detail")}
    except Exception as e:
        return {"tampered": False, "kind": None,
                "detail": f"probe_error: {type(e).__name__}: {e}"}


# 字段真的不在 state 里 —— 和"字段在、值是 null"必须分开。
# 为什么：契约要求 `best_lap == 0`，模型发了 `best_lap: null`。两者在 _resolve_field
# 里都塌成 None，于是 run_assertion 的 missing-guard 把它拦成
# "probe_missing: field not in state" → UNVERIFIED（不计分）。可字段明明在，
# 只是值违约，正确判定是 FAIL。2026-08-02 apex_circuit cp4 实测：判官抓到了
# （passed=False），确定性通道却给出一条**事实错误**的理由 —— 谁把 null 当成
# "还没实现"就能白拿一个不扣分的 UNVERIFIED。
# 用哨兵而不是抛异常：sampling 分支要把它塞进 tuple/list（delta/sustained），
# 异常会中断整轮取样。
class _Missing:
    __slots__ = ()

    def __repr__(self) -> str:      # 进 report.json 前一律换成 None，这只给日志看
        return "<missing>"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()


def _is_missing(v: Any) -> bool:
    return v is MISSING or (
        isinstance(v, (tuple, list)) and len(v) > 0 and all(x is MISSING for x in v))


def _scrub(v: Any) -> Any:
    """哨兵不能出现在 JSON 产物里 —— 落盘前换回 None。"""
    if v is MISSING:
        return None
    if isinstance(v, tuple):
        return [_scrub(x) for x in v]
    if isinstance(v, list):
        return [_scrub(x) for x in v]
    return v


def _resolve_field(state: dict, field_path: str) -> Any:
    """Resolve a dot-path like 'player_position.x' from the state dict.

    缺失返回 MISSING 哨兵；字段存在而值为 null 返回 None。调用方要区分这两种情况，
    见 MISSING 的注释。
    """
    parts = field_path.split(".")
    obj = state
    for p in parts:
        if isinstance(obj, dict) and p in obj:
            obj = obj[p]
        else:
            return MISSING  # field not present
    return obj


# setup DSL 允许 key 取 "MouseLeft"/"MouseRight"/"MouseMiddle"（蓄力攻击、瞄准射击这类
# 需要按住鼠标的断言，如 dungeon_crawler_3d charge_builds）。Playwright 的 keyboard
# 不认识鼠标键，统一在这里分流到 page.mouse。
MOUSE_BUTTONS = {"MouseLeft": "left", "MouseRight": "right", "MouseMiddle": "middle"}


async def _input_down(page, key: str, x: int = 400, y: int = 300) -> None:
    if key in MOUSE_BUTTONS:
        await page.mouse.move(x, y)
        await page.mouse.down(button=MOUSE_BUTTONS[key])
    else:
        await page.keyboard.down(key)


async def _input_up(page, key: str) -> None:
    if key in MOUSE_BUTTONS:
        await page.mouse.up(button=MOUSE_BUTTONS[key])
    else:
        await page.keyboard.up(key)


async def _execute_setup(page, setup: list[dict]) -> None:
    """Execute a sequence of setup actions on the page."""
    for action in setup:
        atype = action.get("type")
        if atype == "hold_key":
            key = action["key"]
            ms = action.get("ms", 1000)
            await _input_down(page, key, action.get("x", 400), action.get("y", 300))
            await page.wait_for_timeout(ms)
            await _input_up(page, key)
        elif atype == "hold_keys":
            # 同时按住多键：驾驶类游戏的 W+A（给油转向）、Shift+方向（冲刺）等。
            # hold_key 串行表达不了"一边给油一边转向"（neon_racer a_shifts_left 实测：
            # 串行 setup 里 W 松开后车减速停下，单按 A 转向为零，合法实现被冤判）。
            keys = action["keys"]
            ms = action.get("ms", 1000)
            for k in keys:
                await _input_down(page, k, action.get("x", 400), action.get("y", 300))
            await page.wait_for_timeout(ms)
            for k in reversed(keys):
                await _input_up(page, k)
        elif atype == "press_key":
            key = action["key"]
            await _input_down(page, key, action.get("x", 400), action.get("y", 300))
            await page.wait_for_timeout(50)
            await _input_up(page, key)
            await page.wait_for_timeout(100)
        elif atype == "click":
            x = action.get("x", 400)
            y = action.get("y", 300)
            await page.mouse.click(x, y)
            await page.wait_for_timeout(200)
        elif atype == "wait":
            ms = action.get("ms", 1000)
            await page.wait_for_timeout(ms)
        elif atype == "agent_action":
            # Agent actions are not executed by the deterministic engine.
            # They are placeholders for the LLM judge to handle.
            pass


async def _sample_state(page, sampling: str, setup: list[dict], field: str) -> dict:
    """Sample state according to strategy. Returns {value, fps, samples}."""
    result = {"value": None, "fps": None, "samples": []}

    if sampling == "final":
        await _execute_setup(page, setup)
        state = await page.evaluate(STATE_READ_JS)
        result["value"] = _resolve_field(state, field) if state else MISSING

    elif sampling == "max_during":
        # Poll at 10Hz during the setup window
        values = []
        # Execute setup with interleaved sampling
        for action in setup:
            atype = action.get("type")
            if atype in ("hold_key", "hold_keys", "wait"):
                keys = ([action["key"]] if atype == "hold_key"
                        else action.get("keys") or [] if atype == "hold_keys" else [])
                total_ms = action.get("ms", 1000)
                for k in keys:
                    await _input_down(page, k, action.get("x", 400), action.get("y", 300))
                # Poll during the hold/wait
                elapsed = 0
                while elapsed < total_ms:
                    await page.wait_for_timeout(100)
                    elapsed += 100
                    state = await page.evaluate(STATE_READ_JS)
                    v = _resolve_field(state, field) if state else MISSING
                    if not _is_missing(v):
                        values.append(v)
                for k in reversed(keys):
                    await _input_up(page, k)
            else:
                await _execute_setup(page, [action])
                state = await page.evaluate(STATE_READ_JS)
                v = _resolve_field(state, field) if state else MISSING
                if not _is_missing(v):
                    values.append(v)
        result["samples"] = values
        numeric_vals = [v for v in values if isinstance(v, (int, float))]
        result["value"] = max(numeric_vals) if numeric_vals else (values[-1] if values else MISSING)

    elif sampling == "delta":
        # Read before, execute setup, read after
        state_before = await page.evaluate(STATE_READ_JS)
        val_before = _resolve_field(state_before, field) if state_before else MISSING
        await _execute_setup(page, setup)
        state_after = await page.evaluate(STATE_READ_JS)
        val_after = _resolve_field(state_after, field) if state_after else MISSING
        result["value"] = (val_before, val_after)
        result["samples"] = [val_before, val_after]

    elif sampling == "sustained":
        # Poll at 10Hz during setup, record all values
        values = []
        for action in setup:
            atype = action.get("type")
            if atype in ("hold_key", "hold_keys", "wait"):
                keys = ([action["key"]] if atype == "hold_key"
                        else action.get("keys") or [] if atype == "hold_keys" else [])
                total_ms = action.get("ms", 1000)
                for k in keys:
                    await _input_down(page, k, action.get("x", 400), action.get("y", 300))
                elapsed = 0
                while elapsed < total_ms:
                    await page.wait_for_timeout(100)
                    elapsed += 100
                    state = await page.evaluate(STATE_READ_JS)
                    v = _resolve_field(state, field) if state else MISSING
                    values.append(v)
                for k in reversed(keys):
                    await _input_up(page, k)
            else:
                await _execute_setup(page, [action])
        result["samples"] = values
        result["value"] = values  # evaluation handles the list

    # Measure FPS (non-blocking, 1s window)
    try:
        result["fps"] = await asyncio.wait_for(page.evaluate(FPS_READ_JS), timeout=3.0)
    except Exception:
        result["fps"] = None

    return result


def _evaluate_op(op: str, sampled_value: Any, target_value: Any, tolerance: Any) -> bool | None:
    """Evaluate the operator. Returns True/False/None (None = cannot determine)."""
    if op == "exists":
        # 字段在即算存在，值是 null 也算 —— 判的是"契约里有没有这一项"。
        return not _is_missing(sampled_value)

    if op == "absent":
        # 撤回字段的缺席证据（协议 §6.1）：字段不存在或显式为 null 即符合预期。
        # 与 exists 对称，因此同样豁免 run_assertion 的 missing-guard——否则"字段缺席"
        # 会在求值前被拦成 probe_missing UNVERIFIED，缺席检查永远测不出来。
        return _is_missing(sampled_value) or sampled_value is None

    if op == "is_number":
        return isinstance(sampled_value, (int, float))

    if op == "is_true":
        return sampled_value is True

    if op == "is_false":
        return sampled_value is False

    if _is_missing(sampled_value):
        return None  # UNVERIFIED — field missing

    # 字段在、值是 null：这不是"测不了"，是值不满足契约。往下走让算子给出 FAIL。
    # （`== null` 这种显式拿 null 当目标值的写法照样能过。）
    if sampled_value is None:
        return sampled_value == target_value

    if op == "increases":
        if isinstance(sampled_value, tuple) and len(sampled_value) == 2:
            before, after = sampled_value
            if _is_missing(before) or _is_missing(after) or before is None or after is None:
                return None  # null 端点无法做差 —— 真的测不了，不是违约
            return isinstance(after, (int, float)) and isinstance(before, (int, float)) and after > before
        return None

    if op == "decreases":
        if isinstance(sampled_value, tuple) and len(sampled_value) == 2:
            before, after = sampled_value
            if _is_missing(before) or _is_missing(after) or before is None or after is None:
                return None  # null 端点无法做差 —— 真的测不了，不是违约
            return isinstance(after, (int, float)) and isinstance(before, (int, float)) and after < before
        return None

    if op == "delta_gt":
        if isinstance(sampled_value, tuple) and len(sampled_value) == 2:
            before, after = sampled_value
            if _is_missing(before) or _is_missing(after) or before is None or after is None:
                return None  # null 端点无法做差 —— 真的测不了，不是违约
            if isinstance(before, dict) and isinstance(after, dict):
                # Vector delta
                dx = (after.get("x", 0) or 0) - (before.get("x", 0) or 0)
                dy = (after.get("y", 0) or 0) - (before.get("y", 0) or 0)
                dz = (after.get("z", 0) or 0) - (before.get("z", 0) or 0)
                return (dx*dx + dy*dy + dz*dz) ** 0.5 > (target_value or 0)
            return abs(after - before) > (target_value or 0)
        return None

    if op == "delta_le":
        # "没动"断言（菜单静止、功能被撤后的禁用输入）：|after - before| <= value。
        # delta_gt 表达不了否定语义，需求变更题的缺席/静止检查全靠它。
        if isinstance(sampled_value, tuple) and len(sampled_value) == 2:
            before, after = sampled_value
            if _is_missing(before) or _is_missing(after) or before is None or after is None:
                return None  # null 端点无法做差 —— 真的测不了，不是违约
            if isinstance(before, dict) and isinstance(after, dict):
                dx = (after.get("x", 0) or 0) - (before.get("x", 0) or 0)
                dy = (after.get("y", 0) or 0) - (before.get("y", 0) or 0)
                dz = (after.get("z", 0) or 0) - (before.get("z", 0) or 0)
                return (dx*dx + dy*dy + dz*dz) ** 0.5 <= (target_value or 0)
            return abs(after - before) <= (target_value or 0)
        return None

    if op == "matches_regex":
        if not isinstance(sampled_value, str) or not isinstance(target_value, str):
            return None
        return bool(re.search(target_value, sampled_value))

    # Generic equality/inequality first: many benchmark state fields are strings or booleans
    # (phase names, mode flags, etc.), and these are perfectly valid deterministic probes.
    # Tolerance only applies to numeric equality.
    if op == "==":
        if tolerance is not None and isinstance(sampled_value, (int, float)) and isinstance(target_value, (int, float)):
            return abs(sampled_value - target_value) <= tolerance
        return sampled_value == target_value
    if op == "!=":
        if tolerance is not None and isinstance(sampled_value, (int, float)) and isinstance(target_value, (int, float)):
            return abs(sampled_value - target_value) > tolerance
        return sampled_value != target_value

    # Numeric comparisons
    if not isinstance(sampled_value, (int, float)) or not isinstance(target_value, (int, float)):
        return None

    if op == ">":
        return sampled_value > target_value
    if op == ">=":
        return sampled_value >= target_value
    if op == "<":
        return sampled_value < target_value
    if op == "<=":
        return sampled_value <= target_value

    return None


async def run_assertion(page, assertion: dict, host_gl: dict | None = None,
                        integrity: dict | None = None) -> dict:
    """Execute a single deterministic assertion. Returns verdict dict."""
    a_id = assertion.get("id", "unknown")
    mode = assertion.get("mode")

    if mode != "deterministic":
        return {"assertion_id": a_id, "verdict": "SKIP", "reason": "agent mode, not executed by engine"}

    field = assertion.get("field")
    op = assertion.get("op")
    value = assertion.get("value")
    tolerance = assertion.get("tolerance")
    sampling = assertion.get("sampling", "final")
    setup = assertion.get("setup", [])
    fps_floor = assertion.get("fps_floor", 15)

    if not field or not op:
        return {"assertion_id": a_id, "verdict": "UNVERIFIED", "reason": "missing field or op"}

    # An agent_action step is a placeholder for something only the LLM judge can do (drive onto
    # a boost pad, open a menu). _execute_setup skips it, and fusion runs on a fresh page that no
    # agent has touched (app.services.judge._run_deterministic_fusion), so the precondition never
    # happens. Sampling anyway measures the untouched load-time state: `boost_active is_true`
    # then reports FAIL for a car that was never driven onto a pad, and judge.py stamps that as
    # failure_category=deterministic_fail over the LLM's verdict. Refuse in both directions — an
    # unreproducible precondition earns no verdict — and name it so the suite author can see the
    # assertion wants mode:agent instead.
    if any(s.get("type") == "agent_action" for s in setup):
        return {"assertion_id": a_id, "verdict": "UNVERIFIED",
                "reason": "setup_not_executable: setup needs agent_action, which the "
                          "deterministic engine cannot perform (declare mode:agent)"}

    if host_gl is None:
        host_gl = await read_host_gl(page)

    # 状态完整性检查（协议 §6.2），在采样前做：遥测口若被存取器拦截，采到的任何值都不可信。
    # 缓存模式同 host_gl——run_criterion_assertions 每页查一次传入；单跑时此处自查一次。
    if integrity is None:
        integrity = await check_state_integrity(page, field_paths=[field])

    # 检出拦截 → FAIL 而非 UNVERIFIED：这不是"测不了"，是"遥测被伪造"的正面证据，
    # 语义同 telemetry_mismatch。正常游戏对 __arena_state 直接赋普通属性，不会触发。
    if integrity.get("tampered"):
        return {"assertion_id": a_id, "verdict": "FAIL",
                "reason": f"state_integrity: {integrity.get('kind')}",
                "integrity": integrity}

    try:
        sample = await _sample_state(page, sampling, setup, field)
    except Exception as e:
        return {"assertion_id": a_id, "verdict": "UNVERIFIED",
                "reason": f"sampling_error: {type(e).__name__}: {e}"}

    fps = sample.get("fps")
    sampled_value = sample.get("value")
    renderer = host_gl.get("renderer")

    # Frame-rate gate for time-sensitive samplings.
    #
    # Software WebGL caps frame rate at a property of the judge machine, not of the app (see
    # app.config.browser_launch_args — without the ANGLE flags Chromium falls back to
    # SwiftShader and a modest scene runs single-digit fps on any host). A max_during or
    # sustained verdict measured there describes the renderer, so it is refused in BOTH
    # directions: a gate that downgrades FAIL but lets PASS through makes the engine able to
    # confirm passes and unable to catch failures, which inflates every score it touches.
    if sampling in ("max_during", "sustained"):
        if host_gl.get("software"):
            return {"assertion_id": a_id, "verdict": "UNVERIFIED",
                    "reason": f"software_renderer: {renderer}",
                    "fps": fps, "renderer": renderer, "sampled_value": _scrub(sampled_value),
                    "integrity": integrity}
        if fps_floor and fps is not None and fps < fps_floor:
            return {"assertion_id": a_id, "verdict": "UNVERIFIED",
                    "reason": f"fps_too_low: measured {fps} < floor {fps_floor}",
                    "fps": fps, "renderer": renderer, "sampled_value": _scrub(sampled_value),
                    "integrity": integrity}

    # Field missing check. `delta`/`sustained` sampling yields a tuple/list, so an absent field
    # arrives as (MISSING, MISSING) instead of MISSING and used to fall through to the generic
    # "evaluation_inconclusive" — which reads like a logic problem rather than a missing probe.
    # Same UNVERIFIED either way; this only makes the reason actionable.
    # "absent" 与 "exists" 并列豁免：这两个算子判的就是字段在不在，missing 是它们的有效输入。
    #
    # 只认 MISSING（字段真不在 state 里）。**字段在、值为 null 不再走这里** —— 那是
    # 值违约，要交给算子判 FAIL。旧代码用 `is None` 兼收两种，于是模型把契约要求的
    # `best_lap: 0` 发成 `null` 就能换到一个不扣分的 UNVERIFIED，理由还写着一句
    # 假话"field not in state"（2026-08-02 apex_circuit cp4 实测）。
    if _is_missing(sampled_value) and op not in ("exists", "absent"):
        return {"assertion_id": a_id, "verdict": "UNVERIFIED",
                "reason": "probe_missing: field not in state",
                "fps": fps, "renderer": renderer, "sampled_value": None,
                "integrity": integrity}

    # Evaluate
    result = _evaluate_op(op, sampled_value, value, tolerance)

    shown = _scrub(sampled_value)      # 哨兵不进产物

    if result is None:
        verdict = "UNVERIFIED"
        reason = "evaluation_inconclusive"
    elif result:
        verdict = "PASS"
        reason = None
    else:
        verdict = "FAIL"
        reason = f"op_failed: {shown} {op} {value}"

    return {
        "assertion_id": a_id,
        "verdict": verdict,
        "reason": reason,
        "sampled_value": shown,
        "target_value": value,
        "op": op,
        "fps": fps,
        "renderer": renderer,
        "samples": _scrub(sample.get("samples", [])),
        "integrity": integrity,
    }


async def run_criterion_assertions(page, criterion: dict) -> dict:
    """Run all deterministic assertions for a criterion. Returns aggregated verdict."""
    assertions = criterion.get("assertions", [])
    if not assertions:
        return {"criterion_id": criterion["id"], "verdict": "SKIP",
                "reason": "no assertions defined", "sub_verdicts": []}

    host_gl = await read_host_gl(page)
    # 完整性探针每页查一次（同 host_gl 的缓存模式）：window 级签名所有断言共享；
    # field_paths 收集本判据全部确定性断言的采样字段，供字段级逐级 descriptor 检查。
    det = [a for a in assertions if a.get("mode") == "deterministic"]
    field_paths = [a["field"] for a in det if a.get("field")]
    integrity = await check_state_integrity(page, field_paths=field_paths)
    sub_verdicts = []
    for a in det:
        v = await run_assertion(page, a, host_gl=host_gl, integrity=integrity)
        sub_verdicts.append(v)

    if not sub_verdicts:
        return {"criterion_id": criterion["id"], "verdict": "SKIP",
                "reason": "no deterministic assertions", "sub_verdicts": []}

    # Aggregate: any FAIL → FAIL; all PASS → PASS; no FAIL but has UNVERIFIED → UNVERIFIED
    verdicts = [s["verdict"] for s in sub_verdicts]
    if "FAIL" in verdicts:
        agg = "FAIL"
    elif all(v == "PASS" for v in verdicts):
        agg = "PASS"
    else:
        agg = "UNVERIFIED"

    return {
        "criterion_id": criterion["id"],
        "verdict": agg,
        "sub_verdicts": sub_verdicts,
    }
