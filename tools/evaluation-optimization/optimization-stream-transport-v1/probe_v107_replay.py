"""Real-API probe: replay the exact v107 killer call in streaming mode.

The frozen payload is the judgment request that killed v107:
output-p6wave1-v107/T013/H14 judgment-0001-r1-a1 (10,086,734 bytes, 12 PNG
evidence images, GLM-5.3-FlashX @ effort high, max_tokens 65536). Its non-
stream curl died after 124.9s with `curl: (56) Recv failure: Connection reset
by peer` -- the GLM gateway resetting a connection silent past ~100s.

This probe reuses those request BYTES with exactly one delta
("stream":false -> "stream":true) and sends it through the shipped
actor-merged-v3 transport (curl -N + Accept: text/event-stream), then
reassembles the SSE stream with actor-merged-v3's own _reassemble_sse_message.

Security: the GLM key is parsed at runtime from the local handover document
(absorb-exp common.load_key); it never lands in argv passed to anyone besides
curl's 0600 header file, in any persisted string (everything passes redact()),
or in the output JSON. Budget: 3 replay calls, hard cap $1 (abort between
calls if exceeded).

Run:  python3 probe_v107_replay.py   (actor base venv python)
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "diagnostic-absorb-exp" / "scripts"))
from common import URL, estimate_cost_usd, load_key, make_redactor, parse_verdict_json, write_json  # noqa: E402

V3 = HERE / "actor-merged-v3"
FROZEN_REQUEST = (ROOT / "output-p6wave1-v107" / "T013" / "H14" / "invocations"
                  / "78af8ca01b734b679e4a70fb4252c9c8" / "request.json")
V107_FAILURE = {"duration_seconds": 124.9066427910002,
                "error": "curl: (56) Recv failure: Connection reset by peer",
                "mode": "non-stream", "http_status": None}
TIMEOUT = 600
MAX_CALLS = 3
MAX_COST_USD = 1.0
MODEL = "GLM-5.3-FlashX"

sys.path.insert(0, str(V3))
from app.services.deepseek_judge import _curl_response, _parse_sse_events, _reassemble_sse_message  # noqa: E402


def build_stream_body():
    raw = FROZEN_REQUEST.read_bytes()
    assert raw.count(b'"stream":false') == 1, "frozen payload stream flag not found exactly once"
    body = raw.replace(b'"stream":false', b'"stream":true')
    return raw, body


def census(raw):
    counts = {}
    for name, _ in _parse_sse_events(raw):
        counts[name] = counts.get(name, 0) + 1
    return counts


def summarize_message(message, redact):
    texts = [block.get("text", "") for block in message.get("content", [])
             if block.get("type") == "text"]
    text = "".join(texts)
    return {
        "message_keys": sorted(message.keys()),
        "content_block_types": [block.get("type") for block in message.get("content", [])],
        "stop_reason": message.get("stop_reason"),
        "usage": message.get("usage"),
        "assistant_text_len": len(text),
        "assistant_text_head": redact(text[:300]),
        "verdict_structure": parse_verdict_json(text),
    }


def replay_with_timeline(url, body, key, redact):
    """Replay 1: identical curl construction to v3 _curl_response(stream=True),
    but reading the pipe ourselves so first-byte and chunk arrival times are
    captured (the 100s-idle-reset mechanism is exactly about arrival timing)."""
    command = ["curl", "-sS", "-N",
               "--max-time", str(TIMEOUT), "--connect-timeout", str(min(30, TIMEOUT)),
               "-X", "POST", url,
               "-H", "Content-Type: application/json", "--data-binary", "@-",
               "-w", "\n%{http_code}",
               "-H", "Accept: text/event-stream"]
    record = {"mode": "timeline", "ttfb_s": None, "chunks": 0, "chunk_times_head": [],
              "max_interchunk_gap_s": 0.0, "response_bytes": 0, "http_status": None,
              "returncode": None, "stderr": "", "status": None}
    started = time.monotonic()
    with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as authorization, \
            tempfile.NamedTemporaryFile() as response_headers:
        authorization.write(f"Authorization: Bearer {key}\n")
        authorization.flush()
        full = command + ["-H", "@" + authorization.name, "--dump-header", response_headers.name]
        process = subprocess.Popen(full, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        process.stdin.write(body)
        process.stdin.close()
        chunks, times, last = [], [], None
        stdout_fd = process.stdout.fileno()
        while True:
            # os.read returns whatever has arrived; a buffered read(65536)
            # would sit silent until EOF and distort the idle-reset evidence.
            try:
                chunk = os.read(stdout_fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            now = time.monotonic()
            if record["ttfb_s"] is None:
                record["ttfb_s"] = round(now - started, 3)
            if last is not None:
                record["max_interchunk_gap_s"] = max(record["max_interchunk_gap_s"],
                                                     round(now - last, 3))
            last = now
            times.append(round(now - started, 3))
            chunks.append(chunk)
            record["chunks"] += 1
            record["response_bytes"] += len(chunk)
        stderr = process.stderr.read().decode("utf-8", "replace")
        process.wait(timeout=60)
        record["returncode"] = process.returncode
        record["stderr"] = redact(stderr[:500])
        record["header_head"] = Path(response_headers.name).read_text(errors="replace")[:120].splitlines()[:1]
    record["duration_s"] = round(time.monotonic() - started, 3)
    record["chunk_times_head"] = times[:12]
    record["chunk_times_tail"] = times[-5:] if len(times) > 12 else []
    raw = b"".join(chunks)
    try:
        wire, status = raw.rsplit(b"\n", 1)
        record["http_status"] = int(status)
    except ValueError:
        record["status"] = "NO_STATUS_LINE"
        return record, raw
    record["wire_bytes"] = len(wire)
    return record, wire


def replay_with_v3_transport(url, body, key, redact):
    """Replays 2-3: the shipped actor-merged-v3 function itself."""
    record = {"mode": "v3-_curl_response"}
    started = time.monotonic()
    try:
        wire = _curl_response(url, body, key, TIMEOUT, stream=True)
        record.update(http_status=wire.status, response_bytes=len(wire),
                      stderr=redact(wire.stderr.decode("utf-8", "replace")[:500]) if wire.stderr else "")
        record["status"] = "WIRE_RECEIVED"
        record["duration_s"] = round(time.monotonic() - started, 3)
        return record, bytes(wire)
    except Exception as error:  # transport failure is a probe result, not a crash
        record["duration_s"] = round(time.monotonic() - started, 3)
        record["status"] = type(error).__name__
        record["error"] = redact(str(error)[:500])
        try:
            record["http_status"] = error.code
        except AttributeError:
            pass
        try:
            record["partial_raw_bytes"] = len(error.raw or b"")
        except AttributeError:
            pass
        raise _ProbeTransportFailure(record)


class _ProbeTransportFailure(Exception):
    def __init__(self, record):
        super().__init__(record.get("error") or record.get("status", "transport failure"))
        self.record = record


def main():
    redact = make_redactor()
    key = load_key()
    frozen_raw, body = build_stream_body()
    probe = {
        "schema": "optimization-stream-transport-v1/probe-v107-replay/v1",
        "purpose": ("Replay the exact v107-killing judgment call "
                    "(T013/H14 judgment-0001-r1-a1) with stream:true through the "
                    "shipped actor-merged-v3 SSE transport; byte-reused request "
                    "payload, single-field delta."),
        "frozen_request": str(FROZEN_REQUEST.relative_to(ROOT)),
        "frozen_request_sha256": hashlib.sha256(frozen_raw).hexdigest(),
        "frozen_request_bytes": len(frozen_raw),
        "stream_request_sha256": hashlib.sha256(body).hexdigest(),
        "stream_request_bytes": len(body),
        "byte_delta": 'only "stream":false -> "stream":true',
        "v107_non_stream_failure": V107_FAILURE,
        "endpoint": URL, "model": MODEL, "timeout_s": TIMEOUT,
        "budget": {"max_calls": MAX_CALLS, "max_cost_usd": MAX_COST_USD,
                   "prior_calls_consumed_by_probe_harness_bugs": 2,
                   "note": "two earlier replays completed at the transport layer but "
                           "their records were lost to probe-script bugs (post-call "
                           "crash, no salvage); both consumed budget, neither is "
                           "counted as evidence"},
        "transport_under_test": "actor-merged-v3/app/services/deepseek_judge.py "
                                "(_curl_response stream=True + _reassemble_sse_message)",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "calls": [],
    }
    total_cost = 0.0
    wire_fixture_saved = False
    outcomes = []
    for index in range(MAX_CALLS):
        if total_cost >= MAX_COST_USD:
            probe["budget"]["aborted_at_cost_cap"] = round(total_cost, 6)
            break
        call = {"replay": index + 1}
        try:
            if index == 0:
                record, wire = replay_with_timeline(URL, body, key, redact)
            else:
                record, wire = replay_with_v3_transport(URL, body, key, redact)
        except _ProbeTransportFailure as failure:
            call.update(failure.record, sse_event_census=None, reassembled=None)
            outcomes.append(False)
            probe["calls"].append(call)
            write_json(HERE / "probe-v107-replay.json", probe)
            continue
        # The transport is done: persist its evidence IMMEDIATELY so no later
        # analysis bug can ever lose a completed call again (lessons from the
        # first two probe runs).
        fixture_dir = HERE / "fixtures"
        fixture_dir.mkdir(exist_ok=True)
        salvage = fixture_dir / f"salvage-replay-{index + 1}.sse.bin"
        salvage.write_bytes(wire)
        call.update(record, wire_salvage=salvage.name,
                    wire_salvage_sha256=hashlib.sha256(wire).hexdigest())
        probe["calls"].append(call)
        write_json(HERE / "probe-v107-replay.json", probe)
        try:
            call["sse_event_census"] = census(wire)
            message = _reassemble_sse_message(wire)
            call["reassembled"] = summarize_message(message, redact)
            call["model_ok"] = message.get("model") in (MODEL, MODEL.lower())
            call["message_stop_seen"] = call["sse_event_census"].get("message_stop") == 1
            call["complete"] = bool(call["message_stop_seen"] and message.get("stop_reason"))
            usage = message.get("usage") or {}
            call["est_cost_usd"] = round(estimate_cost_usd(usage), 6)
            total_cost += call["est_cost_usd"]
            outcomes.append(call["complete"] and call["http_status"] == 200)
            if call["complete"] and not wire_fixture_saved:
                (fixture_dir / "glm-v107-replay-stream-wire.sse.bin").write_bytes(wire)
                probe["wire_fixture"] = "fixtures/glm-v107-replay-stream-wire.sse.bin"
                probe["wire_fixture_sha256"] = hashlib.sha256(wire).hexdigest()
                wire_fixture_saved = True
        except Exception as error:  # analysis failure is recorded, never fatal
            call["analysis_error"] = redact(f"{type(error).__name__}: {error}"[:300])
            outcomes.append(False)
        probe["cumulative_est_cost_usd"] = round(total_cost, 6)
        write_json(HERE / "probe-v107-replay.json", probe)
        print(json.dumps({k: call.get(k) for k in ("replay", "mode", "http_status",
                                                   "ttfb_s", "duration_s", "response_bytes",
                                                   "returncode", "complete", "est_cost_usd")}), flush=True)
    probe["findings"] = {
        "stream_replays_completed": sum(bool(o) for o in outcomes),
        "of": len(outcomes),
        "all_stream_survivors": bool(outcomes) and all(outcomes),
        "v107_non_stream_died_after_s": V107_FAILURE["duration_seconds"],
    }
    probe["finished_at"] = datetime.now(timezone.utc).isoformat()
    write_json(HERE / "probe-v107-replay.json", probe)
    print("PROBE DONE", json.dumps(probe["findings"]), flush=True)


if __name__ == "__main__":
    main()
