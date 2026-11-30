"""Native-input collision calibration for the two T012/cp5 builds; no score publication."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
from math import atan2, degrees, hypot, isfinite
from pathlib import Path
from threading import Thread
from time import monotonic


OBSERVE = """() => {
    const s = window.__arena_state;
    return {
        phase: s.phase, sim: s.elapsed_seconds ?? s.sim_time,
        wind: s.wind_direction, sail: s.sail_setting,
        lock: s.boarding, islets: Array.isArray(s.islets) ? s.islets : [],
        ships: Object.values(s.ships).map(v => ({
            id: v.id ?? v.name, side: v.allegiance ?? v.side,
            x: v.position?.x ?? v.x, z: v.position?.z ?? v.z,
            h: v.heading, grounded: v.grounded, hull: v.hull,
            status: v.status ?? v.outcome, locked: v.locked ?? v.boarding,
            defeated: v.defeated, sail: v.sail_setting,
            deployment: v.sail_deployment, target: v.sail_target,
            no_go: v.no_go_deg ?? v.no_go_degrees
        }))
    };
}"""
SHIP_IDS = {"player", "enemy", "sloop", "consort"}
COORD_RESOLUTION = {"astra": .001, "opus": .01}
NEAR = 15
FLOOR = 4
POLL_SECONDS = .18
MAX_EPISODE_GAP = .5


def distance(a, b):
    return hypot(a["x"] - b["x"], a["z"] - b["z"])


def active(ship, build):
    if build == "opus":
        return ship["defeated"] is False and ship["status"] == "afloat"
    return ship["status"] == "active" and ship["hull"] > 0


def full_sail(player, state, build):
    if build == "astra":
        return state["sail"] == "full" and player["deployment"] == 2
    return player["sail"] == "full"


def pair_rows(state, build):
    ships = state["ships"]
    if len(ships) != 4 or {s["id"] for s in ships} != SHIP_IDS:
        raise ValueError("unexpected fleet membership")
    if "lock" not in state or any(type(s.get("locked")) is not bool for s in ships):
        raise ValueError("uncertain boarding participants")
    lock = state["lock"]
    participants = {lock["attacker"], lock["defender"]} if lock is not None else set()
    if ((lock is not None and len(participants) != 2)
            or participants != {s["id"] for s in ships if s["locked"]}):
        raise ValueError("conflicting boarding participants")
    if any(not all(isfinite(s[k]) for k in ("x", "z", "hull"))
           or not isinstance(s.get("status"), str)
           or s["side"] not in {"enemy", "friendly"}
           or (build == "opus" and type(s.get("defeated")) is not bool)
           for s in ships):
        raise ValueError("missing position, allegiance, or life state")
    error = hypot(COORD_RESOLUTION[build], COORD_RESOLUTION[build])
    for a, b in combinations(ships, 2):
        ids = tuple(sorted((a["id"], b["id"])))
        d = distance(a, b)
        yield ids, d, d - error, d + error, (
            "out" if not (active(a, build) and active(b, build))
            else "boarding" if set(ids) == participants
            else "eligible"
        )


def summarize(trace):
    build = trace["build"]
    episodes, encounters, violations, ambiguous, invalid = [], [], [], [], []
    minimum, boarding_samples, boarding_below_floor, out_below_floor = {}, 0, 0, 0
    playing_times, host_times = [], []
    # Only an observed clear sample can re-arm a pair. An unobserved gap cannot.
    armed = set()
    previous = None
    for i, sample in enumerate(trace["samples"]):
        state = sample["state"]
        try:
            if state["phase"] != "playing":
                armed.clear()
                continue
            t = state["sim"]
            if not isfinite(t) or (previous is not None and t < previous):
                raise ValueError("missing or regressing game clock")
            pairs = list(pair_rows(state, build))
            player = next(s for s in state["ships"] if s["id"] == "player")
            under_full_sail = full_sail(player, state, build)
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            invalid.append({"sample": i, "error": str(error)})
            armed.clear()
            continue
        if previous == t:
            continue
        if previous is not None and t - previous > MAX_EPISODE_GAP:
            armed.clear()
        previous = t
        playing_times.append(t)
        host_times.append(sample["host"])
        boarding_samples += state["lock"] is not None
        for ids, d, low, high, scope in pairs:
            where = {"pair": list(ids), "sample": i, "sim": t, "distance": round(d, 5)}
            if scope == "eligible":
                if ids not in minimum or d < minimum[ids][0]:
                    minimum[ids] = d, where
                if high < FLOOR:
                    violations.append(where)
                elif low < FLOOR:
                    ambiguous.append(where)
            elif high < FLOOR:
                if scope == "boarding":
                    boarding_below_floor += 1
                else:
                    out_below_floor += 1
            if scope != "eligible":
                armed.discard(ids)
            elif low > NEAR:
                armed.add(ids)
            elif high <= NEAR and ids in armed:
                encounters.append(where)
                sides = {s["side"] for s in state["ships"] if s["id"] in ids}
                if "player" in ids and len(sides) == 2 and under_full_sail:
                    episodes.append(where)
                armed.remove(ids)
    final = trace["samples"][-1]["state"] if trace["samples"] else {}
    if trace["errors"]:
        stop_reason = "capture_error"
    elif final.get("phase") not in {"ready", "playing", None}:
        stop_reason = f"game_{final['phase']}"
    elif playing_times and playing_times[-1] >= trace.get("seconds", 150):
        stop_reason = "game_window_elapsed"
    else:
        stop_reason = "incomplete_capture"
    return {
        "status": "FAIL" if violations else "UNKNOWN",
        "reason": ("observed_unlocked_overlap" if violations
                   else "capture_incomplete" if trace["errors"] or invalid
                   else "incomplete_close_approaches" if len(episodes) < 3
                   else "samples_do_not_prove_continuous_separation"),
        "sample_count": len(trace["samples"]), "playing_distinct_samples": len(playing_times),
        "playing_game_seconds": round(playing_times[-1] - playing_times[0], 3) if playing_times else 0,
        "playing_host_seconds": round(host_times[-1] - host_times[0], 3) if host_times else 0,
        "max_game_gap": round(max((b-a for a, b in zip(playing_times, playing_times[1:])), default=0), 3),
        "stop_reason": stop_reason, "last_game_time": final.get("sim"),
        "minima": [where for _, where in sorted(minimum.values(), key=lambda item: item[0])],
        "episodes": episodes, "encounters": encounters, "violations": violations,
        "threshold_ambiguous": ambiguous, "boarding_samples": boarding_samples,
        "boarding_below_floor": boarding_below_floor, "out_below_floor": out_below_floor,
        "invalid_samples": invalid, "errors": trace["errors"],
    }


def angular_delta(a, b):
    return (a - b + 180) % 360 - 180


def bearing(a, b):
    return degrees(atan2(b["x"] - a["x"], a["z"] - b["z"])) % 360


class Chase:
    def __init__(self, route):
        self.route = route
        self.near_since = None
        self.withdraw = None

    def steer(self, state, build):
        player = next(s for s in state["ships"] if s["id"] == "player")
        targets = [s for s in state["ships"] if s["side"] != player["side"] and active(s, build)]
        if not targets or not active(player, build) or player["grounded"] or player["locked"]:
            return None
        target = min(targets, key=lambda s: distance(player, s))
        gap = distance(player, target)
        desired = bearing(player, target)
        if gap <= NEAR:
            self.near_since = state["sim"] if self.near_since is None else self.near_since
            if state["sim"] - self.near_since > 1.8 and self.withdraw is None:
                self.withdraw = desired + 150
        else:
            self.near_since = None
            if gap > 27:
                self.withdraw = None
        if self.withdraw is not None:
            desired = self.withdraw
        if self.route == "sail-aware":
            for island in state["islets"]:
                obstacle = bearing(player, island)
                delta = angular_delta(desired, obstacle)
                clearance = island["shoal_radius"] + 20
                if distance(player, island) < clearance + 65 and abs(delta) < 49:
                    desired = obstacle + (68 if delta >= 0 else -68)
            off_wind = angular_delta(desired, state["wind"])
            no_go = player["no_go"] + 15
            if abs(off_wind) < no_go:
                # Stay on the current tack instead of aiming into the wind.
                current_tack = angular_delta(player["h"], state["wind"])
                desired = state["wind"] + (no_go if current_tack >= 0 else -no_go)
        error = angular_delta(desired, player["h"])
        return "d" if error > 4 else "a" if error < -4 else None


async def capture(args, trace):
    from playwright.async_api import async_playwright

    server = ThreadingHTTPServer(("127.0.0.1", 0),
                                 partial(SimpleHTTPRequestHandler, directory=str(args.game)))
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
            try:
                page = await browser.new_page(viewport={"width": 640, "height": 360})
                page.on("pageerror", lambda error: trace["errors"].append(str(error)))
                await page.route("**/*", lambda route: route.continue_()
                                 if route.request.url.startswith(url + "/") else route.abort())
                await page.goto(url + "/index.html", wait_until="load", timeout=30000)
                await page.wait_for_function("window.__arena_state?.phase === 'ready'", timeout=20000)
                started = monotonic()
                held = None
                controller = Chase(args.route)

                async def send(method, key):
                    before = monotonic() - started
                    await getattr(page.keyboard, method)(key)
                    trace["inputs"].append({"key": key, "kind": method, "start": before,
                                            "end": monotonic() - started})

                await send("press", "Enter")
                for _ in range(2):
                    await send("press", "w")
                    await asyncio.sleep(.1)
                while monotonic() - started < args.seconds * 4 + 5:
                    before = monotonic() - started
                    state = await asyncio.wait_for(page.evaluate(OBSERVE), timeout=12)
                    trace["samples"].append({"host_before": before, "host": monotonic() - started,
                                             "state": state})
                    if state["sim"] >= args.seconds or state["phase"] not in {"playing", "ready"}:
                        break
                    key = controller.steer(state, args.build) if state["phase"] == "playing" else None
                    if held != key:
                        if held:
                            await send("up", held)
                        if key:
                            await send("down", key)
                        held = key
                    await asyncio.sleep(max(0, POLL_SECONDS - (monotonic() - started - before)))
                if held:
                    await send("up", held)
            finally:
                await asyncio.wait_for(browser.close(), timeout=15)
    finally:
        server.shutdown()
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    live = commands.add_parser("capture")
    live.add_argument("build", choices=COORD_RESOLUTION)
    live.add_argument("game", type=Path)
    live.add_argument("output", type=Path)
    live.add_argument("--seconds", type=float, default=150)
    live.add_argument("--route", choices=("direct", "sail-aware"), default="sail-aware")
    replay = commands.add_parser("replay")
    replay.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "capture":
        digest = hashlib.sha256((args.game / "index.html").read_bytes()).hexdigest()
        trace = {"build": args.build, "entry_sha256": digest, "seconds": args.seconds,
                 "route": args.route, "samples": [], "inputs": [], "errors": []}
        with args.output.open("x", encoding="utf-8") as output:
            try:
                asyncio.run(capture(args, trace))
            except Exception as error:
                trace["errors"].append(f"{type(error).__name__}: {error}")
            finally:
                json.dump(trace, output, indent=2, allow_nan=False)
    else:
        trace = json.loads(args.output.read_text(encoding="utf-8"))
    print(json.dumps(summarize(trace), indent=2))


if __name__ == "__main__":
    main()
