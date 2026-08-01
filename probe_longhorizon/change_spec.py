"""change_spec.py — 需求变更长程任务协议（CHANGE_PROTOCOL.md §2/§3）的可执行实现。

纯函数模块：不依赖 playwright / app/，只读 prompt_entry dict。
load_changes() 对 change suite 做 C1-C11 校验，E 级违规 fail-fast 抛 ChangeSpecError；
C8 是 W 级（假变更检测），不阻塞加载，经 collect_warnings() 单独暴露。

checkpoint 下标 k 一律为 0-based：checkpoint k = 前 k+1 轮需求累积生效后的截面。
"""
from __future__ import annotations

import re

# ── R8 断言 schema 枚举表（从 task_admission.py 389-392 行原样复制，避免循环 import：
#    task_admission 的 R12 规则会 import 本模块，反过来不行）────────────────────────
# "absent" 是协议 §6.1 新增算子（字段不存在/为 null → PASS），撤回字段的自动缺席断言靠它，
# 按协议要求同步进 R8 枚举。
VALID_MODES = {"deterministic", "agent"}
VALID_OPS = {">", ">=", "<", "<=", "==", "!=", "exists", "is_number", "is_true",
             "is_false", "increases", "decreases", "delta_gt", "delta_le",
             "matches_regex", "absent"}
VALID_SAMPLING = {"final", "max_during", "delta", "sustained"}

TURN_TYPES = {"build", "add", "modify", "remove"}

# 规范化 turn 缺省补空的 key（协议 §3 load_changes 契约：每个 turn 保证有这些 key）
_TURN_LIST_KEYS = ("criteria_introduced", "criteria_retired",
                   "state_fields_introduced", "state_fields_retired",
                   "absence_assertions", "assets")


class ChangeSpecError(Exception):
    """change suite 结构/语义不合法时 fail-fast 抛出；消息一律带规则编号（C1-C11）。"""


def is_change_suite(prompt_entry: dict) -> bool:
    """有 "changes" 字段即 change suite（协议 §2：不再有 "milestones" 字段）。"""
    return "changes" in prompt_entry


def _word_hits(names, text: str) -> set[str]:
    """在 text 里按整词边界找已知名字（与 task_admission.word_hits 同一实现，复制以免循环依赖）。"""
    hits = set()
    for n in names:
        if re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", text):
            hits.add(n)
    return hits


def _assertion_field_roots(criterion: dict) -> set[str]:
    """判据 assertions 引用的根字段名集合；点路径取根，__arena_state 容器本身不算引用。"""
    roots = set()
    for a in criterion.get("assertions") or []:
        f = a.get("field")
        if f and f != "__arena_state":
            roots.add(f.split(".")[0])
    return roots


def _check_assertions_r8(cid: str, assertions, turn_id: str) -> None:
    """C4 的 R8 部分：replace 后判据对象的每条断言过 task_admission R8 同款 schema 校验。"""
    for ai, a in enumerate(assertions or []):
        a_id = a.get("id", f"assertion[{ai}]")
        if not a.get("id"):
            raise ChangeSpecError(f"C4: turn {turn_id} replace 的判据 {cid!r} 的 assertion #{ai} 缺 id（R8）")
        mode = a.get("mode")
        if mode not in VALID_MODES:
            raise ChangeSpecError(f"C4: turn {turn_id} replace 的判据 {cid!r}/{a_id}: "
                                  f"mode={mode!r} 不合法（须 deterministic|agent）（R8）")
        if mode == "deterministic":
            if not a.get("field"):
                raise ChangeSpecError(f"C4: turn {turn_id} replace 的判据 {cid!r}/{a_id}: "
                                      f"deterministic 缺 field（R8）")
            if a.get("op") not in VALID_OPS:
                raise ChangeSpecError(f"C4: turn {turn_id} replace 的判据 {cid!r}/{a_id}: "
                                      f"op={a.get('op')!r} 不合法（R8）")
        samp = a.get("sampling", "final")
        if samp not in VALID_SAMPLING:
            raise ChangeSpecError(f"C4: turn {turn_id} replace 的判据 {cid!r}/{a_id}: "
                                  f"sampling={samp!r} 不合法（R8）")


def _validate(prompt_entry: dict) -> tuple[list[dict], list[str]]:
    """跑 C1-C11 全部校验，返回 (规范化 turns, C8 警告列表)。E 级违规就地抛 ChangeSpecError。"""
    if not is_change_suite(prompt_entry):
        raise ChangeSpecError("prompt_entry 无 'changes' 字段，不是 change suite（请用 is_change_suite 先判）")
    raw_turns = prompt_entry["changes"]
    if not isinstance(raw_turns, list) or not raw_turns:
        raise ChangeSpecError("C1: changes 必须是非空 list")

    criteria_list = prompt_entry.get("criteria") or []
    criteria_by_id = {c.get("id"): c for c in criteria_list}
    state_schema = prompt_entry.get("state_schema") or {}

    # ── C1：turn 基本结构 + 规范化（缺省 key 补空）────────────────────────────
    turns: list[dict] = []
    seen_ids: set[str] = set()
    for i, raw in enumerate(raw_turns):
        if not isinstance(raw, dict):
            raise ChangeSpecError(f"C1: changes[{i}] 不是 dict")
        tid = raw.get("id")
        if not tid or not isinstance(tid, str):
            raise ChangeSpecError(f"C1: changes[{i}] 的 id 为空或不是字符串")
        if tid in seen_ids:
            raise ChangeSpecError(f"C1: turn id {tid!r} 重复（须唯一）")
        seen_ids.add(tid)
        ttype = raw.get("type")
        if ttype not in TURN_TYPES:
            raise ChangeSpecError(f"C1: turn {tid} 的 type={ttype!r} 不合法（须 build|add|modify|remove）")
        if i == 0 and ttype != "build":
            raise ChangeSpecError(f"C1: 首 turn {tid} 的 type={ttype!r}，必须是 build")
        if not raw.get("message") or not isinstance(raw.get("message"), str):
            raise ChangeSpecError(f"C1: turn {tid} 缺 message（每轮用户消息不能为空）")
        replaced = raw.get("criteria_replaced") or {}
        if not isinstance(replaced, dict):
            raise ChangeSpecError(f"C1: turn {tid} 的 criteria_replaced 必须是 dict（判据 id → 新判据对象）")
        turn = {**raw, "id": tid, "type": ttype, "message": raw["message"],
                "criteria_replaced": dict(replaced)}
        for key in _TURN_LIST_KEYS:
            turn[key] = list(raw.get(key) or [])
        turns.append(turn)

    # ── C9：至少一个 modify 或 remove 轮（否则只是 milestone 加法，不是 change suite）──
    if not any(t["type"] in ("modify", "remove") for t in turns):
        raise ChangeSpecError("C9: suite 没有任何 modify/remove 轮——纯加法需求请走 milestone 体系，"
                              "change suite 必须至少含一个 modify 或 remove 轮")

    # ── C2：criteria_introduced 并集 == criteria 全集，每个判据恰好引入一次 ──────────
    if len(criteria_by_id) != len(criteria_list):
        raise ChangeSpecError("C2: criteria 里存在重复 id，判据全集本身不合法")
    intro_seen: dict[str, str] = {}
    for t in turns:
        for cid in t["criteria_introduced"]:
            if cid not in criteria_by_id:
                raise ChangeSpecError(f"C2: turn {t['id']} 引入未知判据 {cid!r}（不在 criteria 全集中）")
            if cid in intro_seen:
                raise ChangeSpecError(f"C2: 判据 {cid!r} 被引入两次（turn {intro_seen[cid]} 与 "
                                      f"turn {t['id']}），每个判据须恰好引入一次")
            intro_seen[cid] = t["id"]
    never_intro = sorted(set(criteria_by_id) - set(intro_seen))
    if never_intro:
        raise ChangeSpecError(f"C2: 判据 {never_intro} 从未被任何 turn 引入"
                              f"（criteria_introduced 并集须 == criteria 全集）")

    # ── C11：state_schema 键集 == state_fields_introduced 并集；撤回字段须在 schema 中 ──
    fields_intro_union = {f for t in turns for f in t["state_fields_introduced"]}
    fields_retired_union = {f for t in turns for f in t["state_fields_retired"]}
    if set(state_schema) != fields_intro_union:
        extra = sorted(set(state_schema) - fields_intro_union)
        missing = sorted(fields_intro_union - set(state_schema))
        raise ChangeSpecError(f"C11: state_schema 键集 != state_fields_introduced 并集"
                              f"（schema 多出 {extra}，schema 缺 {missing}）——"
                              f"schema 是状态契约单源，两边必须严格对齐")
    for f in sorted(fields_retired_union - set(state_schema)):
        raise ChangeSpecError(f"C11: 撤回字段 {f!r} 不在 state_schema 中（撤回前总得先定义过）")

    # ── C3 + C4 + C8：逐轮时间模拟。retire/replace 目标须已引入且仍生效；
    #    判据不可复活；replace 后 id 不变且过 R8；replace 须有实质差异（W）─────────
    alive: set[str] = set()          # 当前生效判据
    ever_retired: set[str] = set()   # 撤回过的判据（不可复活）
    current: dict[str, dict] = {}    # 判据 id → 当前生效对象（replace 会换内容）
    field_alive: set[str] = set()    # 当前生效 state 字段
    warnings: list[str] = []
    for t in turns:
        for cid in t["criteria_introduced"]:
            if cid in ever_retired:
                raise ChangeSpecError(f"C3: turn {t['id']} 重新引入已撤回的判据 {cid!r}"
                                      f"——判据不可复活，要恢复请写新 id 的判据")
            alive.add(cid)
            current[cid] = criteria_by_id[cid]
        for f in t["state_fields_introduced"]:
            field_alive.add(f)
        for cid, repl in t["criteria_replaced"].items():
            if cid not in alive:
                raise ChangeSpecError(f"C3: turn {t['id']} replace 判据 {cid!r}，"
                                      f"但它尚未引入或已被撤回（retire/replace 目标必须已引入且仍生效）")
            # C4：replace 后判据对象 id 不变 + R8 断言 schema 校验
            if not isinstance(repl, dict):
                raise ChangeSpecError(f"C4: turn {t['id']} replace 判据 {cid!r} 的新对象不是 dict")
            if repl.get("id") != cid:
                raise ChangeSpecError(f"C4: turn {t['id']} replace 把判据 {cid!r} 的 id 改成了 "
                                      f"{repl.get('id')!r}——replace 保持 id 不变、内容整条替换")
            _check_assertions_r8(cid, repl.get("assertions"), t["id"])
            # C8（W 级）：replace 前后须有实质差异，否则是假变更
            old = current[cid]
            if old.get("description") == repl.get("description") and \
                    old.get("assertions") == repl.get("assertions"):
                warnings.append(f"C8: turn {t['id']} replace 判据 {cid!r} 前后 description/assertions "
                                f"完全相同，是假变更（改阈值或改行为至少占一样）")
            current[cid] = repl
        for cid in t["criteria_retired"]:
            if cid not in alive:
                raise ChangeSpecError(f"C3: turn {t['id']} 撤回判据 {cid!r}，"
                                      f"但它尚未引入或已被撤回（retire/replace 目标必须已引入且仍生效）")
            alive.discard(cid)
            ever_retired.add(cid)
        for f in t["state_fields_retired"]:
            if f not in field_alive:
                raise ChangeSpecError(f"C3: turn {t['id']} 撤回 state 字段 {f!r}，"
                                      f"但它此前未引入或已被撤回")
            field_alive.discard(f)

    # ── C7：remove 轮必须含 absence_assertions 或 state_fields_retired（否则撤回不可测）──
    for t in turns:
        if t["type"] == "remove" and not t["absence_assertions"] and not t["state_fields_retired"]:
            raise ChangeSpecError(f"C7: remove 轮 {t['id']} 既无 absence_assertions 也无 "
                                  f"state_fields_retired——撤回没有缺席证据就不可测")

    # ── C5/C6：逐轮字段可见性。判据 k 轮生效时，其 hint/assertions 引用的字段必须
    #    ∈ visible_fields(k)；引用已撤回字段单列 C6（撤回时须连带 retire/replace 读者）──
    vis: list[str] = []
    ret: set[str] = set()
    live_order: list[str] = []
    live_obj: dict[str, dict] = {}
    for k, t in enumerate(turns):
        for cid in t["criteria_introduced"]:
            live_order.append(cid)
            live_obj[cid] = criteria_by_id[cid]
        for cid, repl in t["criteria_replaced"].items():
            live_obj[cid] = repl
        for cid in t["criteria_retired"]:
            live_order.remove(cid)
            live_obj.pop(cid, None)
        for f in t["state_fields_introduced"]:
            if f not in vis:
                vis.append(f)
        ret.update(t["state_fields_retired"])
        vis_set = set(vis) - ret
        for cid in live_order:
            c = live_obj[cid]
            refs = _word_hits(list(state_schema), c.get("verification_hint", "")) \
                | _assertion_field_roots(c)
            for f in sorted(refs - vis_set):
                if f in ret:
                    raise ChangeSpecError(
                        f"C6: 判据 {cid!r} 在 checkpoint {k}（turn {t['id']}）仍生效，"
                        f"却引用了已撤回字段 {f!r}——撤回字段时必须连带 retire/replace 还在读它的判据")
                owner = next((turns[j]["id"] for j in range(len(turns))
                              if f in turns[j]["state_fields_introduced"]), None)
                where = f"它第 {owner} 轮才引入" if owner else "它从未被引入"
                raise ChangeSpecError(
                    f"C5: 判据 {cid!r} 在 checkpoint {k}（turn {t['id']}）生效，"
                    f"但其 hint/assertions 引用了该轮不可见字段 {f!r}（{where}，模型此刻不知道它存在）")

    # ── C10：防泄漏。第 k 轮 message 不得词边界匹配到 k 轮之后才引入的 state 字段名
    #    （>3 字符才查，避免 x/y 这类短名误报）──────────────────────────────────
    for k, t in enumerate(turns):
        future = [f for j in range(k + 1, len(turns))
                  for f in turns[j]["state_fields_introduced"] if len(f) > 3]
        for f in sorted(_word_hits(future, t["message"])):
            owner = next(turns[j]["id"] for j in range(k + 1, len(turns))
                         if f in turns[j]["state_fields_introduced"])
            raise ChangeSpecError(
                f"C10: turn {t['id']} 的 message 提到了 {owner} 才引入的 state 字段 {f!r}"
                f"——第 k 轮消息只许说第 k 轮的事，不得泄露未来需求")

    return turns, warnings


def load_changes(prompt_entry: dict) -> list[dict]:
    """校验 change suite（C1-C11 的 E 级规则）并返回规范化 turns。

    每个 turn 保证有这些 key（缺省补空）：id, type, message, criteria_introduced,
    criteria_retired, criteria_replaced(dict), state_fields_introduced,
    state_fields_retired, absence_assertions, assets。W 级问题见 collect_warnings()。
    """
    turns, _ = _validate(prompt_entry)
    return turns


def collect_warnings(prompt_entry: dict) -> list[str]:
    """返回 W 级校验警告（目前只有 C8 假变更检测）；E 级违规同样抛 ChangeSpecError。"""
    _, warnings = _validate(prompt_entry)
    return warnings


def _checkpoint_state(prompt_entry: dict, k: int) -> dict:
    """算 checkpoint k（0-based）的完整截面：生效判据/新增 id/可见字段/撤回字段/缺席断言。

    先过 load_changes 全量校验——所有查询函数只对合法 suite 有定义，脏数据 fail-fast。
    """
    turns = load_changes(prompt_entry)
    if not 0 <= k < len(turns):
        raise ChangeSpecError(f"checkpoint 下标 {k} 越界（共 {len(turns)} 轮，合法 0..{len(turns) - 1}）")
    criteria_by_id = {c["id"]: c for c in prompt_entry.get("criteria") or []}

    order: list[str] = []            # 生效判据 id，按引入顺序
    current: dict[str, dict] = {}    # 生效判据 id → 对象（replace 已应用）
    new_at: list[list[str]] = []     # 每轮首次生效的 id（introduced + replaced）
    vis: list[str] = []              # 累积引入字段（保持引入顺序）
    ret: list[str] = []              # 累积撤回字段（保持撤回顺序）
    author_absence: list[dict] = []  # 各轮作者写的 absence_assertions（截至 k）
    for j in range(k + 1):
        t = turns[j]
        new_at.append(list(t["criteria_introduced"]) + list(t["criteria_replaced"]))
        for cid in t["criteria_introduced"]:
            order.append(cid)
            current[cid] = criteria_by_id[cid]
        for cid, repl in t["criteria_replaced"].items():
            current[cid] = repl
        for cid in t["criteria_retired"]:
            order.remove(cid)
            current.pop(cid, None)
        for f in t["state_fields_introduced"]:
            if f not in vis:
                vis.append(f)
        for f in t["state_fields_retired"]:
            ret.append(f)
        author_absence.extend(t["absence_assertions"])

    ret_set = set(ret)
    # 撤回字段的自动缺席断言（协议 §2：deterministic / op=absent / 空 setup），id 供计分溯源
    auto_absence = [{"id": f"absent__{f}", "mode": "deterministic",
                     "field": f, "op": "absent", "setup": []} for f in ret]
    return {
        "turns": turns,
        "active": [current[cid] for cid in order],
        "new_ids": new_at[k],
        "visible": [f for f in vis if f not in ret_set],
        "retired": ret,
        "absence": auto_absence + author_absence,
    }


def active_criteria(prompt_entry: dict, k: int) -> list[dict]:
    """checkpoint k 的生效判据对象列表（replace 已应用、retired 已移除），按引入顺序。"""
    return _checkpoint_state(prompt_entry, k)["active"]


def active_ids(prompt_entry: dict, k: int) -> list[str]:
    """checkpoint k 的生效判据 id 列表，按引入顺序。"""
    return [c["id"] for c in _checkpoint_state(prompt_entry, k)["active"]]


def new_ids(prompt_entry: dict, k: int) -> list[str]:
    """第 k 轮首次生效的判据 id：本轮 introduced + replaced（replace 视为重新引入）。"""
    return _checkpoint_state(prompt_entry, k)["new_ids"]


def regression_ids(prompt_entry: dict, k: int) -> list[str]:
    """checkpoint k 的回归判据 id：active_ids(k) − new_ids(k)，保持引入顺序。"""
    state = _checkpoint_state(prompt_entry, k)
    new = set(state["new_ids"])
    return [c["id"] for c in state["active"] if c["id"] not in new]


def visible_fields(prompt_entry: dict, k: int) -> list[str]:
    """checkpoint k 的生效状态契约字段：累积 introduced − 累积 retired，保持引入顺序。"""
    return _checkpoint_state(prompt_entry, k)["visible"]


def retired_fields(prompt_entry: dict, k: int) -> list[str]:
    """截至 checkpoint k 已撤回的 state 字段，保持撤回顺序。"""
    return _checkpoint_state(prompt_entry, k)["retired"]


def absence_assertions(prompt_entry: dict, k: int) -> list[dict]:
    """checkpoint k 的缺席检查：撤回字段的自动 absent 断言 + 各轮作者的 absence_assertions。"""
    return _checkpoint_state(prompt_entry, k)["absence"]


def render_state_contract(prompt_entry: dict, k: int) -> str:
    """渲染 checkpoint k 的 window.__arena_state 契约文本块（描述取自 state_schema 单源）。

    形如：
        window.__arena_state = {
          score, // current score, starts at 0
          paddle_x, // paddle center x in pixels
        };
    """
    fields = visible_fields(prompt_entry, k)
    schema = prompt_entry.get("state_schema") or {}
    lines = [f"  {f}, // {schema.get(f, '')}".rstrip() for f in fields]
    return "window.__arena_state = {\n" + "\n".join(lines) + "\n};"
