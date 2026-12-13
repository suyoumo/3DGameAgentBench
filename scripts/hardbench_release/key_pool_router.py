#!/usr/bin/env python3
"""Reusable async multi-key LLM router with instant failover, cooldown auto-recovery, and live telemetry.

Designed as an opt-in building block for HardBench v3.1 evaluation pipelines:
  - Loads configured CH1..CHn keys from a channel env dict.
  - Routes each request to the least-loaded healthy key under its concurrency semaphore.
  - Immediately fails over on quota exhaustion (5-hour limit / 402 / insufficient_quota),
    temporary 429 rate limits, fatal auth/model errors (401/403/404), or transient errors.
  - Automatically recovers cooled-down keys once their cooldown window expires.
  - Optionally flushes atomic per-key concurrency snapshots to a JSON telemetry file
    consumed by eval_monitor.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from app.services.lean_assertion.cartographer import make_openai_llm_caller

QUOTA_COOLDOWN_S = 900.0  # 15 min before auto-reprobing quota-exhausted keys
RATE_COOLDOWN_S = 45.0    # 45s cooldown on temporary 429 rate-limit


def discover_channels(env: dict[str, str]) -> list[str]:
    """Discover all configured CH<n> channels sorted numerically."""
    chs: list[str] = []
    for k in env:
        m = re.match(r"^(CH\d+)_API_KEY$", k)
        if m:
            ch = m.group(1)
            if env.get(k) and env.get(f"{ch}_BASE_URL") and env.get(f"{ch}_MODEL"):
                chs.append(ch)
    chs.sort(key=lambda c: int(c[2:]))
    return chs


def classify_api_error(msg: str) -> str:
    """Classify an API error string into 'quota' | 'fatal' | 'rate' | 'transient'."""
    low = str(msg or "").lower()
    if any(
        p in low
        for p in (
            "usage limit",
            "5-hour",
            "insufficient_quota",
            "exceeded_current_quota",
            "quota",
            "balance",
            "http 402",
        )
    ):
        return "quota"
    if any(p in low for p in ("http 401", "http 403", "http 404", "invalid_api_key", "access_forbidden")):
        return "fatal"
    if any(p in low for p in ("http 429", "1302", "rate limit", "rate_limit", "too many requests")):
        return "rate"
    return "transient"


def preflight_probe_channels(
    env: dict[str, str],
    ch_ids: list[str],
    *,
    timeout_s: float = 20.0,
) -> dict[str, str]:
    """Probe configured keys with realistic params; return initial state per channel."""
    states: dict[str, str] = {}
    for ch in ch_ids:
        base_url = env[f"{ch}_BASE_URL"].rstrip("/")
        api_key = env[f"{ch}_API_KEY"]
        model = env[f"{ch}_MODEL"]
        is_kimi = "kimi" in model.lower() or "k3" in model.lower()
        payload = {
            "model": model,
            "temperature": 1.0 if is_kimi else 0.0,
            "max_tokens": 64,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "Reply valid JSON only."},
                {"role": "user", "content": 'Return {"ok": true}'},
            ],
        }
        req = urllib.request.Request(
            base_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "claude-code/1.0",
            },
        )
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                dt_ms = round((time.monotonic() - t0) * 1000)
                print(f"[PREFLIGHT] OK       {ch} ({model}, HTTP {resp.status}, {dt_ms}ms)", flush=True)
                states[ch] = "active"
        except urllib.error.HTTPError as exc:
            raw_err = exc.read()
            err_txt = raw_err.decode("utf-8", errors="replace")[:160]
            kind = classify_api_error(f"HTTP {exc.code}: {err_txt}")
            if kind == "quota":
                print(f"[PREFLIGHT] COOLDOWN {ch} ({model}, quota_exhausted): {err_txt}", flush=True)
                states[ch] = "cooldown_quota"
            elif kind == "fatal":
                print(f"[PREFLIGHT] DISABLED {ch} ({model}, HTTP {exc.code}): {err_txt}", flush=True)
                states[ch] = "disabled_fatal"
            elif kind == "rate":
                print(f"[PREFLIGHT] COOLDOWN {ch} ({model}, rate_429): {err_txt}", flush=True)
                states[ch] = "cooldown_429"
            else:
                print(f"[PREFLIGHT] WARN     {ch} ({model}, HTTP {exc.code}, keeping active): {err_txt}", flush=True)
                states[ch] = "active"
        except Exception as exc:
            print(f"[PREFLIGHT] WARN     {ch} ({model}, {type(exc).__name__}): {exc}", flush=True)
            states[ch] = "cooldown_429"
    if not any(s == "active" for s in states.values()):
        raise RuntimeError("[PREFLIGHT] Zero active API keys available; aborting.")
    return states


class KeyPoolRouter:
    """Unified async LLM router with per-key concurrency limits, instant failover, and cooldown auto-recovery."""

    def __init__(
        self,
        env: dict[str, str],
        ch_ids: list[str],
        init_states: dict[str, str] | None = None,
        *,
        telemetry_file: Path | None = None,
        quota_cooldown_s: float = QUOTA_COOLDOWN_S,
        rate_cooldown_s: float = RATE_COOLDOWN_S,
        caller_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.start_ts = time.time()
        self.phase = "init"
        self.done = 0
        self.total = 0
        self.s2_done_batches = 0
        self.s2_total_batches = 0
        self.ch_ids = list(ch_ids)
        self.telemetry_file = telemetry_file
        self.quota_cooldown_s = float(quota_cooldown_s)
        self.rate_cooldown_s = float(rate_cooldown_s)
        self._callers: dict[str, Any] = {}
        self._sems: dict[str, asyncio.Semaphore] = {}
        self._cooldown_until: dict[str, float] = {}
        self.channels: dict[str, dict[str, Any]] = {}
        self._last_flush = 0.0
        self._rr_cursor = 0
        now = time.time()
        states = init_states or {}
        factory = caller_factory or make_openai_llm_caller

        for ch in self.ch_ids:
            api_conc = int(env.get(f"{ch}_API_CONC", "8"))
            rpm = float(env.get(f"{ch}_RPM", "60"))
            model = env[f"{ch}_MODEL"]
            base_url = env[f"{ch}_BASE_URL"]
            api_key = env[f"{ch}_API_KEY"]
            self._callers[ch] = factory(
                base_url=base_url,
                api_key=api_key,
                model=model,
                api_concurrency=api_conc,
                max_rpm=rpm,
            )
            self._sems[ch] = asyncio.Semaphore(max(1, api_conc))
            st_name = states.get(ch, "active")
            cd = 0.0
            if st_name == "cooldown_quota":
                cd = now + self.quota_cooldown_s
            elif st_name == "cooldown_429":
                cd = now + self.rate_cooldown_s
            self._cooldown_until[ch] = cd
            self.channels[ch] = {
                "channel": ch,
                "model": model,
                "base_url": base_url,
                "configured_api_conc": api_conc,
                "rpm_limit": rpm,
                "status": st_name,
                "cooldown_until": cd,
                "in_flight_api": 0,
                "peak_in_flight_api": 0,
                "total_api_calls": 0,
                "ok_api_calls": 0,
                "err_429": 0,
                "err_quota": 0,
                "err_other": 0,
                "failover_out": 0,
                "tripped": st_name in ("cooldown_quota", "disabled_fatal"),
                "last_error": "",
                "last_active_ts": 0.0,
            }

    def active_configured_conc(self) -> int:
        now = time.time()
        tot = 0
        for ch in self.ch_ids:
            c = self.channels[ch]
            if c["status"] != "disabled_fatal" and now >= self._cooldown_until[ch]:
                tot += c["configured_api_conc"]
        return tot

    def _pick_channel(self, excluded: set[str], *, is_long_plan: bool = False) -> str | None:
        now = time.time()
        cands: list[tuple[float, int, str]] = []
        for idx, ch in enumerate(self.ch_ids):
            if ch in excluded:
                continue
            c = self.channels[ch]
            if c["status"] == "disabled_fatal":
                continue
            if now < self._cooldown_until[ch]:
                continue
            if c["status"] in ("cooldown_quota", "cooldown_429"):
                c["status"] = "active"
                c["tripped"] = False
                c["cooldown_until"] = 0.0
                print(f"[KEY-POOL] AUTO-RECOVER {ch} ({c['model']}) back to active pool", flush=True)
            cap = max(1, c["configured_api_conc"])
            in_f = c["in_flight_api"]
            if in_f >= cap:
                continue
            util = in_f / cap
            if is_long_plan and "m3.1-flash" in c["model"].lower():
                util += 0.45
            rr = (idx - self._rr_cursor) % max(1, len(self.ch_ids))
            cands.append((util, rr, ch))
        if not cands:
            for idx, ch in enumerate(self.ch_ids):
                if ch in excluded:
                    continue
                c = self.channels[ch]
                if c["status"] == "disabled_fatal" or now < self._cooldown_until[ch]:
                    continue
                util = c["in_flight_api"] / max(1, c["configured_api_conc"])
                if is_long_plan and "m3.1-flash" in c["model"].lower():
                    util += 0.45
                rr = (idx - self._rr_cursor) % max(1, len(self.ch_ids))
                cands.append((util, rr, ch))
        if not cands:
            return None
        cands.sort(key=lambda x: (x[0], x[1]))
        chosen = cands[0][2]
        self._rr_cursor = (self.ch_ids.index(chosen) + 1) % len(self.ch_ids)
        return chosen

    async def call_llm(self, *args: Any, **kwargs: Any) -> Any:
        sys_prompt = str(args[0]) if args else str(kwargs.get("system_prompt") or "")
        is_long_plan = ("scenarios" in sys_prompt and "steps" in sys_prompt) or ("readonly_inspect_js" in sys_prompt)
        excluded: set[str] = set()
        last_exc: Exception | None = None
        max_hops = max(4, len(self.ch_ids) + 2)

        for _hop in range(max_hops):
            ch = self._pick_channel(excluded, is_long_plan=is_long_plan)
            if ch is None:
                now = time.time()
                future_cds = [
                    self._cooldown_until[c] - now
                    for c in self.ch_ids
                    if self.channels[c]["status"] != "disabled_fatal" and self._cooldown_until[c] > now
                ]
                if not future_cds:
                    break
                wait_s = max(0.05, min(30.0, min(future_cds)))
                await asyncio.sleep(wait_s)
                excluded.clear()
                continue

            c = self.channels[ch]
            caller = self._callers[ch]
            async with self._sems[ch]:
                c["in_flight_api"] += 1
                if c["in_flight_api"] > c["peak_in_flight_api"]:
                    c["peak_in_flight_api"] = c["in_flight_api"]
                c["total_api_calls"] += 1
                c["last_active_ts"] = time.time()
                self.flush()
                try:
                    res = await caller(*args, **kwargs)
                    c["ok_api_calls"] += 1
                    return res
                except Exception as exc:
                    last_exc = exc
                    msg = str(exc)
                    kind = classify_api_error(msg)
                    c["last_error"] = msg[:160]
                    now = time.time()
                    if kind == "quota":
                        c["err_quota"] += 1
                        c["err_429"] += 1
                        c["failover_out"] += 1
                        c["status"] = "cooldown_quota"
                        c["tripped"] = True
                        c["cooldown_until"] = now + self.quota_cooldown_s
                        self._cooldown_until[ch] = c["cooldown_until"]
                        excluded.add(ch)
                    elif kind == "fatal":
                        c["err_other"] += 1
                        c["failover_out"] += 1
                        c["status"] = "disabled_fatal"
                        c["tripped"] = True
                        excluded.add(ch)
                    elif kind == "rate":
                        c["err_429"] += 1
                        c["failover_out"] += 1
                        c["status"] = "cooldown_429"
                        c["cooldown_until"] = now + self.rate_cooldown_s
                        self._cooldown_until[ch] = c["cooldown_until"]
                        excluded.add(ch)
                    else:
                        c["err_other"] += 1
                        c["failover_out"] += 1
                        excluded.add(ch)
                finally:
                    c["in_flight_api"] = max(0, c["in_flight_api"] - 1)
                    c["last_active_ts"] = time.time()
                    self.flush()

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("[KEY-POOL] No healthy API key available to serve request.")

    def make_callable(self) -> Any:
        async def _fn(*args: Any, **kwargs: Any) -> Any:
            return await self.call_llm(*args, **kwargs)

        _fn._judge_model = "multi-key-pool"  # type: ignore[attr-defined]
        return _fn

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        ch_snapshot: dict[str, Any] = {}
        for ch in self.ch_ids:
            c = dict(self.channels[ch])
            cd_rem = max(0, round(self._cooldown_until[ch] - now))
            c["cooldown_remaining_s"] = cd_rem
            if c["status"] in ("cooldown_quota", "cooldown_429") and cd_rem == 0:
                c["status"] = "active"
                c["tripped"] = False
            ch_snapshot[ch] = c
        return {
            "timestamp": now,
            "pid": os.getpid(),
            "phase": self.phase,
            "done": self.done,
            "total": self.total,
            "s2_done_batches": self.s2_done_batches,
            "s2_total_batches": self.s2_total_batches,
            "elapsed_s": round(now - self.start_ts, 1),
            "channels": ch_snapshot,
        }

    def flush(self, force: bool = False) -> None:
        if self.telemetry_file is None:
            return
        now = time.time()
        if not force and (now - self._last_flush) < 1.5:
            return
        self._last_flush = now
        try:
            self.telemetry_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.telemetry_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.telemetry_file)
        except Exception:
            pass
