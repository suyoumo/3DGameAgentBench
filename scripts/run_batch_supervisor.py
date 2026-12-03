"""Keep the final-round parent shards moving across several providers without supervision.

    python scripts/run_batch_supervisor.py <spec-root> [--cycle-minutes 60] [--once]

Every cycle recomputes the shards that still have no final report, splits them by stable hash
across the providers whose Arena service is up, and waits for those drivers. A provider that
reports a rejected model name is dropped for the rest of the run instead of being retried.
When nothing is left the supervisor writes `supervisor_state.json` with `"done": true` and exits.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

MODELS = ("claude-opus-5-1m", "claude-opus-55-1m", "gpt6-astra")
FINAL = {"completed", "failed", "unmeasurable"}
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
DEFAULT_STATE_DIR = Path.home() / "Desktop" / "3DGameAgentBench_Results" / "supervisor"
CONFIG = DEFAULT_STATE_DIR / "providers.json"
PROVIDERS = [
    {"name": "mmar", "port": 8424, "workers": 8, "harness": "deepseek-api+MiniMax-M3.1-Flash",
     "env": str(DEFAULT_STATE_DIR / "env_minimax.sh")},
    {"name": "stepr", "port": 8426, "workers": 4, "harness": "deepseek-api+step-5-preview",
     "env": str(DEFAULT_STATE_DIR / "env_step.sh"), "max_atoms": 4},
    {"name": "kimir1", "port": 8425, "workers": 3, "harness": "deepseek-api+k3.1-pro-highspeed",
     "env": str(DEFAULT_STATE_DIR / "env_kimi1.sh")},
    {"name": "kimir2", "port": 8428, "workers": 3, "harness": "deepseek-api+k3.1-pro-highspeed",
     "env": str(DEFAULT_STATE_DIR / "env_kimi2.sh")},
]


def load_providers() -> list[dict]:
    """Re-read the provider list every cycle so capacity can change without a restart."""
    if CONFIG.is_file():
        return json.loads(CONFIG.read_text())["providers"]
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps({"providers": PROVIDERS}, ensure_ascii=False, indent=1))
    return PROVIDERS


def final_status(shard: Path) -> str | None:
    for report in sorted(shard.glob("report*/*.json")):
        if ".specifications" in report.as_posix():
            continue
        try:
            row = (json.loads(report.read_text()).get("rounds") or [{}])[-1]
        except ValueError:
            continue
        status = row.get("task_status")
        if status in FINAL:
            return status
    return None


def remaining(spec_root: Path) -> list[Path]:
    left = []
    for shard in sorted(spec_root.glob("*/*/parent_shards/*")):
        if not shard.is_dir():
            continue
        if shard.parents[1].name not in MODELS:
            continue
        if not (shard / "prepared/trajectory.json").is_file():
            continue
        if final_status(shard) is None:
            left.append(shard)
    return left


def reap_orphans() -> int:
    """A client whose driver died keeps an Arena slot forever; kill it."""
    import subprocess
    drivers = set(subprocess.run(["pgrep", "-f", "run_final_only_shards"],
                                 capture_output=True, text=True).stdout.split())
    table = subprocess.run(["ps", "-eo", "pid,ppid,command"],
                           capture_output=True, text=True).stdout
    killed = 0
    for line in table.splitlines():
        if "run_folder_trajectory.py" not in line:
            continue
        pid, ppid = line.split(None, 2)[:2]
        if ppid not in drivers:
            subprocess.run(["kill", "-9", pid])
            killed += 1
    return killed


def sweep(spec_root: Path, provider: str, *, live_minutes: int = 30) -> int:
    """Drop this provider's stale reports so an interrupted run is retried next cycle.

    Scoped to `report_<provider>` so a concurrent session's in-flight reports are never touched.
    A report rewritten within `live_minutes` belongs to a run that is still going: it is skipped
    even when its status looks unfinished, because deleting it would strand a healthy shard.
    """
    from scripts.heal_shard_reports import is_stale
    removed = 0
    cutoff = time.time() - live_minutes * 60
    for pattern in (f"*/*/parent_shards/*/report_{provider}/*.json",
                    f"*/*/parent_shards/*/atom_splits/*/*/report_{provider}/*.json"):
        for path in spec_root.glob(pattern):
            if ".specifications" in path.as_posix():
                continue
            if path.stat().st_mtime > cutoff:
                continue
            try:
                document = json.loads(path.read_text())
            except ValueError:
                continue
            if is_stale(document):
                path.unlink()
                removed += 1
    return removed


def atom_count(shard: Path) -> int:
    """A parent's size decides whether one judgment call can finish inside the model's cap."""
    try:
        candidate = next((shard / "prepared").glob("cp*.candidate.json"))
        rows = json.loads(candidate.read_text())["detailed_rubrics"]["rubrics"]
        return sum(len(row.get("atoms") or []) for row in rows)
    except (StopIteration, OSError, ValueError, KeyError):
        return 99


def assign(left: list[Path], providers: list[dict]) -> dict[str, list[Path]]:
    """Route by capability, then balance: small parents to the provider with a small output cap."""
    queues = {provider["name"]: [] for provider in providers}
    for shard in sorted(left, key=atom_count):
        size = atom_count(shard)
        eligible = [p for p in providers if size <= p.get("max_atoms", 99)]
        if not eligible:
            eligible = providers
        target = min(eligible, key=lambda p: len(queues[p["name"]]))
        queues[target["name"]].append(shard)
    return queues


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.4)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def provider_env(path: str) -> dict:
    """The spec review runs in the driver, so the provider's JUDGE_* must reach the child."""
    values = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def provider_ready(provider: dict) -> bool:
    """A provider whose quota window is exhausted burns one bogus report per shard.

    Probe with a four-token request before spending a lane. Only an explicit 429/401/403 counts as
    not ready; a network blip must not hold back a provider that would otherwise work.
    """
    env = provider_env(provider["env"])
    base = (env.get("JUDGE_BASE_URL") or "").rstrip("/")
    key = env.get("JUDGE_API_KEY") or env.get("DEEPSEEK_API_KEY") or ""
    if not base or not key:
        return True
    model = provider["harness"].split("+", 1)[-1]
    anthropic = "anthropic" in base or env.get("JUDGE_API_PROTOCOL") == "anthropic"
    url = f"{base}/v1/messages" if anthropic else f"{base}/chat/completions"
    body = json.dumps({"model": model, "max_tokens": 4,
                       "messages": [{"role": "user", "content": "p"}]}).encode()
    headers = {"content-type": "application/json"}
    headers["x-api-key" if anthropic else "Authorization"] = (
        key if anthropic else f"Bearer {key}")
    if anthropic:
        headers["anthropic-version"] = "2023-06-01"
    request = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            return response.status == 200
    except urllib.error.HTTPError as error:
        return error.code not in (401, 403, 429)
    except Exception:
        return True


def launch(spec_root: Path, provider: dict, shard_list: Path) -> subprocess.Popen:
    command = [sys.executable, str(REPO / "scripts/run_final_only_shards.py"), str(spec_root),
               "--api", f"http://127.0.0.1:{provider['port']}",
               "--workers", str(provider["workers"]), "--easy-first", "--no-heal",
               "--shard-list", str(shard_list), "--provider", provider["name"],
               "--harness", provider["harness"]]
    if provider.get("max_atoms") is not None:
        command += ["--max-atoms", str(provider["max_atoms"])]
    env = {**os.environ, **provider_env(provider["env"])}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO), str(REPO / "runtime_module"), str(REPO / "authoring_module")])
    log_dir = spec_root / "_supervisor_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen(command, cwd=str(REPO), env=env,
                            stdout=open(log_dir / f"drv-{provider['name']}.log", "a"),
                            stderr=subprocess.STDOUT)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("--cycle-minutes", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    state_path = args.spec_root / "supervisor_state.json"
    disabled: dict[str, float] = {}
    cycle = 0
    while True:
        cycle += 1
        left = remaining(args.spec_root)
        # A provider dropped for quota comes back after its window; 5 hours is the Kimi/MiniMax cycle.
        for name, at in list(disabled.items()):
            if time.monotonic() - at > 5 * 3600:
                disabled.pop(name)
        live = [p for p in load_providers()
                if p["name"] not in disabled and listening(p["port"]) and provider_ready(p)]
        state = {"cycle": cycle, "at": time.strftime("%H:%M:%S"), "remaining": len(left),
                 "providers": [p["name"] for p in live],
                 "disabled": sorted(disabled), "done": not left}
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1))
        print(json.dumps(state, ensure_ascii=False), flush=True)
        if not left:
            print(json.dumps({"stopped": "nothing left"}), flush=True)
            return
        if not live:
            # Every channel is resting: stay alive and re-check instead of ending the batch.
            print(json.dumps({"waiting": "no live provider", "retry_in_seconds": 600}),
                  flush=True)
            time.sleep(600)
            continue
        reaped = reap_orphans()
        if reaped:
            print(json.dumps({"reaped_orphans": reaped}), flush=True)
        for provider in live:
            assert Path(provider["env"]).is_file(), provider["env"]
            print(json.dumps({"swept": provider["name"],
                              "stale_reports": sweep(args.spec_root, provider["name"])}),
                  flush=True)
        queues = assign(left, live)
        children = {}
        log_dir = args.spec_root / "_supervisor_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        for provider in live:
            queue_file = log_dir / f"supervisor_{provider['name']}.txt"
            queue_file.write_text("\n".join(str(path) for path in queues[provider["name"]]) + "\n")
            (log_dir / f"drv-{provider['name']}.log").write_text("")
            children[provider["name"]] = (launch(args.spec_root, provider, queue_file), provider)
        deadline = time.monotonic() + args.cycle_minutes * 60
        while time.monotonic() < deadline and any(process.poll() is None
                                                  for process, _ in children.values()):
            time.sleep(10)
            for name, (process, _) in list(children.items()):
                if process.poll() is None:
                    continue
                text = (log_dir / f"drv-{name}.log").read_text(errors="replace").lower()
                if ("provider rejects the harness model name" in text
                        or "provider quota exhausted" in text):
                    disabled[name] = time.monotonic()
        for process, _ in children.values():
            if process.poll() is None:
                process.terminate()
        for process, _ in children.values():
            try:
                process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                process.kill()
        if args.once:
            return


if __name__ == "__main__":
    main()
