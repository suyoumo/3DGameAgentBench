"""Backfill arena_dsh_trace lines into completed dsh attempt logs.

Reads each lane's attempt logs, derives per-round seq windows from the
recorded arena_dsh_turn lines, pulls the tool-call events from the dsh web
service session, and appends them as arena_dsh_trace records.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import dsh_web


async def backfill_lane(client: dsh_web.DshWebClient, lane_dir: Path) -> int:
    log_dir = lane_dir / "logs"
    if not log_dir.is_dir():
        return 0
    rounds: list[tuple[int, Path, str, int]] = []
    for path in sorted(log_dir.glob("*.jsonl")):
        if "arena_dsh_trace" in path.read_text(encoding="utf-8"):
            continue
        position, session_id, final_seq = None, None, None
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "arena_user_message":
                position = event.get("round_position")
            elif event.get("type") == "arena_dsh_turn":
                session_id = event.get("session_id")
                final_seq = event.get("seq")
        if position is not None and session_id and final_seq:
            rounds.append((position, path, session_id, int(final_seq)))
    rounds.sort(key=lambda item: item[0])
    appended = 0
    previous_seq = 0
    for position, path, session_id, final_seq in rounds:
        try:
            trace = await client.read_trace(session_id, final_seq, previous_seq)
        except dsh_web.DshWebError as error:
            print(f"  round {position}: trace unavailable ({error.code})", file=sys.stderr)
            previous_seq = final_seq
            continue
        with path.open("a", encoding="utf-8") as stream:
            for entry in trace:
                stream.write(json.dumps({"type": "arena_dsh_trace", **entry}, ensure_ascii=False) + "\n")
        appended += len(trace)
        print(f"  round {position}: +{len(trace)} trace records")
        previous_seq = final_seq
    return appended


async def main() -> None:
    lanes_root = Path("sandbox/authoring-lanes").resolve()
    client = await dsh_web.dsh_web_client(spawn=False)
    total = 0
    for lane_dir in sorted(lanes_root.glob("*/lane-*")):
        print(f"lane {lane_dir.parent.name}/{lane_dir.name}:")
        total += await backfill_lane(client, lane_dir)
    print(f"total appended: {total}")


if __name__ == "__main__":
    asyncio.run(main())
