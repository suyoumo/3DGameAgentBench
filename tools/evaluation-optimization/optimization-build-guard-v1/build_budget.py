"""build_budget — build 输出预算管理（build 浪费治理三件套 2/3）。

实证基础（diagnostic-anonymous-review-v4b/summary.md E2：build 占 MiniMax
provider 调用秒 58.6%，55% build 调用失败）：76% 的 build 失败里 ~8% 是
**65536 max_tokens 一刀切的大输出在慢服务窗口下 600 秒超时**。一刀切
65536 让每个 build（不论 spec 大小）都背着最慢大包的尾部时延；小 spec
根本用不到这么多 token，却在慢窗口里陪着一起超时。

行为规约（对应任务条款 + 用户裁决 2026-11-16）：

  1. 按 spec 复杂度（**atom 数 × 场景数**）动态建议 max_output_tokens：
       简单  score < 5     -> 16384
       中等  5 <= score <= 15 -> 32768
       复杂  score > 15    -> 65536
     不再用 65536 一刀切：只有复杂 spec 才配 64K。三档取冻结 driver 已认可
     的 token_budgets 阶梯等值对（16K/32K/64K）；裁决否决过 49152 中间值
     （无实证支持，且历史多个 build/review 在 64K 处发生 64000 截断——
     复杂场景需要完整 64K，简单/中等场景不应背着 64K 大包在慢窗口里陪跑）。
     spec 不可得时取中档 32768（绝不因"不知道"就上 64K）。
  2. build 超时建议值 = 历史成功 build 时长的 **p75**（线性插值）而非固定
     600s；历史不足 ``timeout_min_samples``（默认 3）个样本时退回 600s
     fallback，历史会随每次成功 build 自学习。
  3. 每父项 build 计数器 + 上限 3：第 4 次起需要 MAIN 批准
     （spec 带 ``main_approval``），拒绝与批准都写 escalation 事件
     （``build-budget-events.jsonl``，可审计）。

接口：``BuildBudgetManager.recommend_budget(spec) -> BuildBudget``。
每次 recommend 即预占一个 build 名额（build_guard 适配器在每个 build 调用
前调用一次；被拒绝的 recommend 不消耗名额）。

计数器与历史落盘 ``build-budget-state.json``（tmp+os.replace 原子写），
launcher 崩溃重启后名额与 p75 历史不丢。

零 API、零凭据、零网络：纯计算模块，测试全离线。spec 的键名约定宽松
（atoms/atom_count/atomic_checks；scenarios/scenario_count，取 int 或
list 长度），无任何本 37 题硬编码。
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCHEMA = "build-budget/v1"
STATE_SCHEMA = "build-budget-state/v1"
STATE_NAME = "build-budget-state.json"
EVENTS_NAME = "build-budget-events.jsonl"

ATOM_KEYS = ("atoms", "atom_count", "num_atoms", "atomic_checks")
SCENARIO_KEYS = ("scenarios", "scenario_count", "num_scenarios")
PARENT_KEYS = ("parent", "parent_key")


class BuildBudgetConfig:
    """预算策略参数。默认值即任务条款（含 2026-11-16 用户裁决）：三分档
    16384/32768/65536（driver 阶梯等值对 16K/32K/64K）、每父项上限 3、
    p75 超时（不足 3 样本退 600s）。"""

    def __init__(
        self,
        *,
        simple_below: float = 5,
        complex_above: float = 15,
        tier_max_output_tokens: Sequence[int] = (16384, 32768, 65536),
        max_builds_per_parent: int = 3,
        timeout_fallback_seconds: float = 600.0,
        timeout_min_samples: int = 3,
        timeout_floor_seconds: float = 60.0,
        timeout_cap_seconds: Optional[float] = None,
        history_cap: int = 200,
    ) -> None:
        if len(tier_max_output_tokens) != 3:
            raise ValueError("tier_max_output_tokens must have exactly 3 entries "
                             "(simple, medium, complex)")
        if not simple_below <= complex_above:
            raise ValueError("tier thresholds must satisfy simple_below <= complex_above")
        self.simple_below = float(simple_below)
        self.complex_above = float(complex_above)
        self.tier_max_output_tokens = tuple(int(t) for t in tier_max_output_tokens)
        self.max_builds_per_parent = int(max_builds_per_parent)
        self.timeout_fallback_seconds = float(timeout_fallback_seconds)
        self.timeout_min_samples = int(timeout_min_samples)
        self.timeout_floor_seconds = float(timeout_floor_seconds)
        self.timeout_cap_seconds = (None if timeout_cap_seconds is None
                                    else float(timeout_cap_seconds))
        self.history_cap = int(history_cap)
        # 裁决 2026-11-16：复杂档 = 65536（driver 阶梯 16K/32K/64K 的顶格，
        # 历史实证 64000 截断说明复杂 build 需要完整 64K）。仍禁止超过 64K
        # 阶梯顶格的自造档位。
        for token in self.tier_max_output_tokens:
            if token > 65536:
                raise ValueError("tier budgets must stay within the frozen "
                                 f"driver ladder (16K/32K/64K; got {token})")


# ------------------------------------------------------------ spec analysis
def _extract_count(spec: Dict[str, Any], keys: Sequence[str]) -> Optional[int]:
    """宽松键名提取计数：int 直取，list/dict 取长度，缺失返回 None。"""
    for key in keys:
        if key in spec:
            value = spec[key]
            if isinstance(value, bool):
                continue
            if isinstance(value, int):
                return value
            if isinstance(value, (list, tuple, dict)):
                return len(value)
            if isinstance(value, str) and value.isdigit():
                return int(value)
    return None


def complexity_from_spec(spec: Dict[str, Any]) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """-> (atoms, scenarios, score=atoms*scenarios)。

    scenarios 缺失而 atoms 在场时按 1 计（等价于纯 atom 数分档）；
    两者皆不可得 -> (None, None, None)（调用方走中档 fallback）。
    """
    if not isinstance(spec, dict):
        raise ValueError("spec must be a dict")
    atoms = _extract_count(spec, ATOM_KEYS)
    scenarios = _extract_count(spec, SCENARIO_KEYS)
    if atoms is None and scenarios is None:
        return None, None, None
    if scenarios is None:
        scenarios = 1
    if atoms is None:
        atoms = 1
    return atoms, scenarios, atoms * scenarios


def percentile75(samples: Sequence[float]) -> float:
    """p75（线性插值，numpy-free）。空序列抛 ValueError。"""
    if not samples:
        raise ValueError("percentile75 of empty sample list")
    ordered = sorted(float(s) for s in samples)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * 0.75
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[int(rank)]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def timeout_from_history(history: Sequence[float],
                         config: Optional[BuildBudgetConfig] = None
                         ) -> Tuple[float, str, Optional[float], int]:
    """历史成功时长 -> (timeout_seconds, basis, p75, n)。

    样本数 >= timeout_min_samples 时取 p75（向上取整秒，floor 下限、cap 上限）；
    否则退回 fallback 600s（basis="fallback_no_history"）。
    """
    cfg = config or BuildBudgetConfig()
    samples = [float(h) for h in history]
    if len(samples) >= cfg.timeout_min_samples:
        p75 = percentile75(samples)
        timeout = max(cfg.timeout_floor_seconds, math.ceil(p75))
        if cfg.timeout_cap_seconds is not None and timeout > cfg.timeout_cap_seconds:
            timeout = math.ceil(cfg.timeout_cap_seconds)
        return float(timeout), "p75_history", p75, len(samples)
    return cfg.timeout_fallback_seconds, "fallback_no_history", None, len(samples)


def _tier_for(score: Optional[int], config: BuildBudgetConfig) -> Tuple[str, int]:
    if score is None:
        return "medium", config.tier_max_output_tokens[1]
    if score < config.simple_below:
        return "simple", config.tier_max_output_tokens[0]
    if score > config.complex_above:
        return "complex", config.tier_max_output_tokens[2]
    return "medium", config.tier_max_output_tokens[1]


@dataclass
class BuildBudget:
    """recommend_budget 的返回值：一次 build 的完整预算决定。"""

    parent: str
    allowed: bool
    build_attempt: int                 # 本次是第几个 build（1 起）
    builds_used_before: int
    builds_cap: int
    max_output_tokens: int
    tier: str                          # "simple" | "medium" | "complex"
    atoms: Optional[int] = None
    scenarios: Optional[int] = None
    complexity_score: Optional[int] = None
    timeout_seconds: float = 600.0
    timeout_basis: str = "fallback_no_history"   # 或 "p75_history"
    timeout_p75_seconds: Optional[float] = None
    timeout_sample_count: int = 0
    requires_main_approval: bool = False
    escalation: Optional[Dict[str, Any]] = None
    notes: List[str] = field(default_factory=list)
    decided_at: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "schema": SCHEMA,
            "parent": self.parent,
            "allowed": self.allowed,
            "build_attempt": self.build_attempt,
            "builds_used_before": self.builds_used_before,
            "builds_cap": self.builds_cap,
            "max_output_tokens": self.max_output_tokens,
            "tier": self.tier,
            "atoms": self.atoms,
            "scenarios": self.scenarios,
            "complexity_score": self.complexity_score,
            "score_formula": "atoms*scenarios",
            "timeout_seconds": self.timeout_seconds,
            "timeout_basis": self.timeout_basis,
            "timeout_p75_seconds": self.timeout_p75_seconds,
            "timeout_sample_count": self.timeout_sample_count,
            "requires_main_approval": self.requires_main_approval,
            "escalation": self.escalation,
            "notes": list(self.notes),
            "decided_at": self.decided_at,
        }


# ------------------------------------------------------------------ engine
class BuildBudgetManager:
    """预算引擎：分档 max_output_tokens + p75 超时 + 每父项计数器/上限。"""

    def __init__(
        self,
        *,
        config: Optional[BuildBudgetConfig] = None,
        clock=None,
        state_dir: Optional[str] = None,
    ) -> None:
        self.config = config or BuildBudgetConfig()
        self.clock = clock or _SystemClockShim()
        self.state_dir = os.path.abspath(state_dir) if state_dir else None
        self.parents: Dict[str, int] = {}
        self.history: List[float] = []
        self._load_state()

    # -- 主接口：recommend_budget(spec) -> BuildBudget ----------------------
    def recommend_budget(self, spec: Dict[str, Any]) -> BuildBudget:
        parent = self._parent_of(spec)
        atoms, scenarios, score = complexity_from_spec(spec)
        tier, tokens = _tier_for(score, self.config)
        notes: List[str] = []
        if score is None:
            notes.append("spec complexity unresolvable; medium tier "
                         "(never the 65536 one-size-fits-all)")
        used = self.parents.get(parent, 0)
        cap = self.config.max_builds_per_parent
        attempt = used + 1
        needs_approval = used >= cap  # 第 cap+1 个 build 起需要 MAIN
        approval = spec.get("main_approval")

        timeout, basis, p75, sample_count = self._recommend_timeout()

        if needs_approval:
            if approval:
                self.parents[parent] = attempt
                escalation = self._escalation(
                    parent, used, attempt, "build_cap_exceeded_main_approved",
                    approval=approval)
                budget = BuildBudget(
                    parent=parent, allowed=True, build_attempt=attempt,
                    builds_used_before=used, builds_cap=cap,
                    max_output_tokens=tokens, tier=tier,
                    atoms=atoms, scenarios=scenarios, complexity_score=score,
                    timeout_seconds=timeout, timeout_basis=basis,
                    timeout_p75_seconds=p75, timeout_sample_count=sample_count,
                    requires_main_approval=True, escalation=escalation,
                    notes=notes + ["MAIN approval consumed; attempt beyond cap"],
                    decided_at=self.clock.now())
                self._append_event({"event": "budget_recommended",
                                    **budget.as_dict()})
                self._save_state()
                return budget
            escalation = self._escalation(
                parent, used, attempt, "build_cap_exceeded_escalation",
                approval=None)
            budget = BuildBudget(
                parent=parent, allowed=False, build_attempt=attempt,
                builds_used_before=used, builds_cap=cap,
                max_output_tokens=tokens, tier=tier,
                atoms=atoms, scenarios=scenarios, complexity_score=score,
                timeout_seconds=timeout, timeout_basis=basis,
                timeout_p75_seconds=p75, timeout_sample_count=sample_count,
                requires_main_approval=True, escalation=escalation,
                notes=notes + [f"per-parent build cap {cap} reached; MAIN "
                               f"approval (spec['main_approval']) required"],
                decided_at=self.clock.now())
            self._append_event({"event": "budget_refused",
                                **budget.as_dict()})
            return budget  # 拒绝不消耗名额

        self.parents[parent] = attempt
        budget = BuildBudget(
            parent=parent, allowed=True, build_attempt=attempt,
            builds_used_before=used, builds_cap=cap,
            max_output_tokens=tokens, tier=tier,
            atoms=atoms, scenarios=scenarios, complexity_score=score,
            timeout_seconds=timeout, timeout_basis=basis,
            timeout_p75_seconds=p75, timeout_sample_count=sample_count,
            notes=notes, decided_at=self.clock.now())
        self._append_event({"event": "budget_recommended", **budget.as_dict()})
        self._save_state()
        return budget

    # -- 成功时长自学习（p75 历史）-----------------------------------------
    def note_build_success(self, duration_seconds: float,
                           parent: Optional[str] = None) -> None:
        duration = float(duration_seconds)
        if duration <= 0:
            return
        self.history.append(duration)
        if len(self.history) > self.config.history_cap:
            self.history = self.history[-self.config.history_cap:]
        self._append_event({"event": "build_success_recorded",
                            "parent": parent or "unknown",
                            "duration_seconds": duration,
                            "history_size": len(self.history),
                            "at": self.clock.now()})
        self._save_state()

    # -- 观测接口 ----------------------------------------------------------
    def builds_used(self, parent: str) -> int:
        return self.parents.get(parent, 0)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "parents": dict(self.parents),
            "history": list(self.history),
        }

    # -- 内部 --------------------------------------------------------------
    def _parent_of(self, spec: Dict[str, Any]) -> str:
        for key in PARENT_KEYS:
            value = spec.get(key)
            if isinstance(value, str) and value:
                return value
        raise ValueError(
            "spec must identify its parent (spec['parent']) - the per-parent "
            "build counter is unenforceable without it")

    def _recommend_timeout(self) -> Tuple[float, str, Optional[float], int]:
        return timeout_from_history(self.history, self.config)

    def _escalation(self, parent: str, used: int, attempt: int, event: str,
                    *, approval: Any) -> Dict[str, Any]:
        record = {
            "event": event,
            "parent": parent,
            "builds_used_before": used,
            "attempted_build": attempt,
            "builds_cap": self.config.max_builds_per_parent,
            "at": self.clock.now(),
        }
        if approval is not None:
            record["approval"] = approval
        self._append_event(record)
        return record

    def _append_event(self, payload: Dict[str, Any]) -> None:
        if not self.state_dir:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        path = os.path.join(self.state_dir, EVENTS_NAME)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False,
                                    sort_keys=True, default=str) + "\n")

    def _save_state(self) -> None:
        if not self.state_dir:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        path = os.path.join(self.state_dir, STATE_NAME)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self.snapshot(), handle, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    def _load_state(self) -> None:
        if not self.state_dir:
            return
        path = os.path.join(self.state_dir, STATE_NAME)
        if not os.path.isfile(path):
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.loads(handle.read())
        except (OSError, ValueError):
            return  # 状态损坏 -> 从空计数重新开始（宁可多一次 MAIN 批准）
        if data.get("schema") != STATE_SCHEMA:
            return
        self.parents = {str(k): int(v)
                        for k, v in (data.get("parents") or {}).items()}
        self.history = [float(d) for d in (data.get("history") or [])
                        if isinstance(d, (int, float))]


class _SystemClockShim:
    def now(self) -> float:
        return time.time()


# --------------------------------------------------- stateless convenience
def recommend_output_tokens(spec: Dict[str, Any],
                            config: Optional[BuildBudgetConfig] = None) -> Tuple[str, int]:
    """无状态便捷函数：spec -> (tier, max_output_tokens)。"""
    cfg = config or BuildBudgetConfig()
    _, _, score = complexity_from_spec(spec)
    return _tier_for(score, cfg)


def recommend_timeout(history: Sequence[float],
                      config: Optional[BuildBudgetConfig] = None) -> Tuple[float, str, Optional[float], int]:
    """无状态便捷函数：历史时长 -> (timeout_seconds, basis, p75, n)。"""
    return timeout_from_history(history, config)


def main(argv=None) -> int:  # pragma: no cover - 操作员入口
    """离线 CLI：对一份 spec JSON 出预算建议（零网络零凭据）。"""
    import argparse

    parser = argparse.ArgumentParser(description=(
        "HardBench build_budget (build 浪费治理 2/3): complexity-tiered "
        "max_output_tokens (16384/32768/65536 by complexity, never "
        "one-size-fits-all), p75 timeout, "
        "per-parent build cap 3 with MAIN escalation"))
    parser.add_argument("--spec", metavar="SPEC_JSON",
                        help="spec file; must carry 'parent' plus atoms/scenarios")
    parser.add_argument("--state-dir", default=None,
                        help="persist counters/history here (build-budget-state.json)")
    args = parser.parse_args(argv)

    if not args.spec:
        parser.print_help()
        return 2
    with open(args.spec, encoding="utf-8") as handle:
        spec = json.loads(handle.read())
    manager = BuildBudgetManager(state_dir=args.state_dir)
    budget = manager.recommend_budget(spec)
    print(json.dumps(budget.as_dict(), ensure_ascii=False, indent=1))
    return 0 if budget.allowed else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
