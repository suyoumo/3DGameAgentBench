"""Apply a validated checkpoint inside the legacy judge's browser before its agent starts."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from app.services.progress_validation import BOOT
from app.services.scene_start import progress_plan
from app.services.scoring import JudgeUnmeasurable

log = logging.getLogger(__name__)

PORT_WAIT_SECONDS = 30
STEP_SECONDS = 30
HOST_GRACE_SECONDS = 15
HANDOVER_ID = "arena-progress-handover"
HANDOVER_TEXT = "游戏已暂停 · 点击画面继续 / Paused — click anywhere to continue"
ARRIVE_JS = """async c => {
    const run=async s=>{const v=(0,eval)(s);return await(typeof v==='function'?v():v)};
    await run(c.prepare_js); return {ready: await run(c.ready_js), state: await run(c.observe_js)};
}"""
RESUME_TIMEOUT_MS = 8_000
HANDOVER_JS = """({resume_js, running_js, timeout_ms}) => {
    const d=document.createElement('div');d.id='arena-progress-handover';d.textContent=__TEXT__;
    d.style='position:fixed;inset:0;z-index:2147483647;display:flex;align-items:center;justify-content:center;'
        +'background:rgba(0,0,0,0.55);color:#fff;font:600 28px sans-serif;cursor:pointer;user-select:none';
    d.onclick=()=>{
        const state=window.__arenaCheckpointResume={status:'pending',running:null,error:null};
        window.__arenaResumeError=null;d.remove();window.__arenaResumedAt=Date.now();
        const ready=code=>{try {const v=(0,eval)(code);return (typeof v==='function'?v():v)===true;}
            catch(e){return false}};
        const resumed=(async()=>{
            const v=(0,eval)(resume_js);await Promise.resolve(typeof v==='function'?v():v);
            const deadline=Date.now()+timeout_ms;
            while(!ready(running_js)){
                if(Date.now()>=deadline) throw new Error('running_js is not true after resume_js');
                await new Promise(r=>setTimeout(r,50));
            }
        })();
        const timeout=new Promise((_,reject)=>setTimeout(()=>reject(new Error(
            'resume_js or running_js did not settle within '+timeout_ms+' ms')),timeout_ms));
        Promise.race([resumed,timeout]).then(
            ()=>Object.assign(state,{status:'resumed',running:true,error:null}),
            e=>{const detail=String(e);window.__arenaResumeError=detail;
                Object.assign(state,{status:'failed',running:false,error:detail})});
    };
    document.body.append(d);
}""".replace("__TEXT__", json.dumps(HANDOVER_TEXT, ensure_ascii=False))
HANDOVER_CHECK_JS = (f"() => {{ const d = document.getElementById('{HANDOVER_ID}'); "
                     "const x = Math.floor(innerWidth / 2), y = Math.floor(innerHeight / 2); "
                     "if (!d) return {layer: false, center_hit: false, x, y}; "
                     "const e = document.elementFromPoint(x, y); "
                     "return {layer: true, center_hit: !!e && (e === d || d.contains(e)), x, y}; }")
RESUME_STATE_JS = "() => window.__arenaCheckpointResume || null"
RESUME_SETTLED_JS = ("() => !!window.__arenaCheckpointResume && "
                     "window.__arenaCheckpointResume.status !== 'pending'")


class StartFailed(Exception):
    """The validated plugin did not boot, arrive, or install its paused handover."""

    def __init__(self, stage: str, detail: str, arrival: dict | None = None):
        super().__init__(f"{stage}: {detail}")
        self.stage, self.detail, self.arrival = stage, str(detail)[:2000], arrival


def call(function_js: str, *args) -> str:
    return f"() => ({function_js})({', '.join(json.dumps(a, ensure_ascii=False) for a in args)})"


async def browser_port(judge_dir: Path, *, wait: float = PORT_WAIT_SECONDS) -> int:
    path = Path(judge_dir) / ".browser_port"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while True:
        try:
            port = int(path.read_text().strip())
            if 0 < port < 65536:
                return port
        except (OSError, ValueError):
            pass
        if loop.time() >= deadline:
            raise JudgeUnmeasurable("page_load", f"browser server wrote no .browser_port within {wait} s")
        await asyncio.sleep(0.1)


async def _health(client: httpx.AsyncClient) -> None:
    try:
        response = await asyncio.wait_for(client.get("/"), 10)
        body = json.loads(response.content, parse_constant=str)
        detail = None if body == {"status": "alive"} else f"health check answered {response.content[:200]!r}"
    except asyncio.TimeoutError:
        detail = "health check did not answer within 10 s"
    except (httpx.TransportError, ValueError) as error:
        detail = f"{type(error).__name__}: {error}"
    if detail:
        raise JudgeUnmeasurable("page_load", f"browser server unreachable: {detail}")


async def _send(client: httpx.AsyncClient, record: dict, stage: str, cmd: str, args: list,
                seconds: float) -> dict:
    limit = seconds + HOST_GRACE_SECONDS
    started = time.monotonic()
    try:
        response = await asyncio.wait_for(client.post("/", json={"cmd": cmd, "args": list(args)}), limit)
    except asyncio.TimeoutError as error:
        raise StartFailed(stage, f"{cmd} did not finish within {limit} s") from error
    except httpx.TransportError as error:
        raise JudgeUnmeasurable("page_load", f"browser server unreachable during {stage}: {error}") from error
    try:
        body = json.loads(response.content, parse_constant=str)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise JudgeUnmeasurable("page_load", f"browser server returned an invalid body during {stage}")
    record.setdefault("steps", []).append(
        {"stage": stage, "cmd": cmd, "ms": round((time.monotonic() - started) * 1000)})
    if "error" in body:
        raise StartFailed(stage, body["error"])
    return body


async def _wait_until(client, record, stage: str, expression: str, seconds: float, failure: str) -> None:
    body = await _send(client, record, stage, "wait_until", [expression, seconds], seconds)
    if body.get("satisfied") is not True:
        raise StartFailed(stage, body.get("err") or failure)


def jump_hook(package: dict, control_id: str, record: dict, *, transport: httpx.AsyncBaseTransport | None = None,
              port_wait: float = PORT_WAIT_SECONDS) -> Callable[[dict], Awaitable[None]]:
    plan = progress_plan(package)
    control = next((c for c in plan.controls if c.id == control_id), None)
    if control is None or control_id not in package.get("validated_controls", []):
        raise ValueError(f"control {control_id!r} is not a validated control of this plugin")

    async def hook(info: dict) -> None:
        port = await browser_port(Path(info["judge_dir"]), wait=port_wait)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", transport=transport,
                                     trust_env=False, timeout=None) as client:
            await _health(client)
            step = STEP_SECONDS
            await _wait_until(client, record, "native_boot", call(BOOT, plan.native_boot_js), step,
                              "native_boot_js is not true")
            await _wait_until(client, record, "control_boot", call(BOOT, control.boot_js), step,
                              "control boot_js is not true")
            limit_ms = round(step * 1000)
            arrive = (f"() => Promise.race([({ARRIVE_JS})({json.dumps(control.model_dump(), ensure_ascii=False)}), "
                      f"new Promise((_, reject) => setTimeout(() => reject(new Error("
                      f"'arrival did not finish within {limit_ms} ms')), {limit_ms}))])")
            result = (await _send(client, record, "arrival", "eval", [arrive], step)).get("result")
            arrival = result if isinstance(result, dict) else {"ready": result}
            record["arrival"] = {"ready": arrival.get("ready"), "state": arrival.get("state")}
            if arrival.get("ready") is not True:
                raise StartFailed("arrival", "control ready_js is not true after its prepare_js", arrival)

            handover = {"resume_js": control.resume_js, "running_js": control.running_js,
                        "timeout_ms": RESUME_TIMEOUT_MS}
            await _send(client, record, "handover", "eval", [call(HANDOVER_JS, handover)], step)
            check = (await _send(client, record, "handover", "eval", [HANDOVER_CHECK_JS], step)).get("result")
            record["handover"] = check if isinstance(check, dict) else {"layer": False, "center_hit": False}
            if record["handover"].get("layer") is not True:
                raise StartFailed("handover", "handover layer is missing after injection")
            if record["handover"].get("center_hit") is not True:
                raise StartFailed("handover", "handover layer does not cover the viewport centre")
        log.info("Checkpoint %s reached in %s; paused for the agent's first click", control_id, info["judge_dir"])

    return hook


def resume_check_hook(package: dict, control_id: str, record: dict, *,
                      transport: httpx.AsyncBaseTransport | None = None,
                      port_wait: float = PORT_WAIT_SECONDS) -> Callable[[dict], Awaitable[None]]:
    plan = progress_plan(package)
    control = next((c for c in plan.controls if c.id == control_id), None)
    if control is None or control_id not in package.get("validated_controls", []):
        raise ValueError(f"control {control_id!r} is not a validated control of this plugin")

    async def hook(info: dict) -> None:
        port = await browser_port(Path(info["judge_dir"]), wait=port_wait)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", transport=transport,
                                     trust_env=False, timeout=None) as client:
            result = (await _send(client, record, "resume", "eval", [RESUME_STATE_JS], STEP_SECONDS)).get("result")
            if result is None:
                raise StartFailed("handover", "the judge agent did not click the checkpoint handover")
            if not isinstance(result, dict):
                raise JudgeUnmeasurable("page_load", "browser server returned an invalid resume state")
            if result.get("status") == "pending":
                await _wait_until(client, record, "resume", RESUME_SETTLED_JS,
                                  RESUME_TIMEOUT_MS / 1000 + 2, "resume validation did not settle")
                result = (await _send(client, record, "resume", "eval", [RESUME_STATE_JS], STEP_SECONDS)).get("result")
            record["resume"] = result if isinstance(result, dict) else {"status": "invalid"}
            if not isinstance(result, dict):
                raise JudgeUnmeasurable("page_load", "browser server returned an invalid resume state")
            if result.get("status") == "failed":
                raise StartFailed("resume", result.get("error") or "resume_js failed")
            if result.get("status") != "resumed" or result.get("running") is not True:
                raise StartFailed("resume", result.get("error") or "running_js was not validated after resume_js")

    return hook
