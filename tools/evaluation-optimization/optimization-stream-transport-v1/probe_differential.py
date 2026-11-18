"""One-off differential diagnostics after the 0/3 probe result (calls 6-7).

Question A (temporal control): does the v107-EXACT non-stream replay (original
bytes, no -N, no Accept header) still upload and generate now, or does the
gateway currently reset it too? Distinguishes "stream:true triggers the RST"
from "gateway currently degraded".

Question B (partial-wire forensics): capture and census the partial SSE wire
of a v3-transport stream replay that dies mid-stream (~800KB observed).

Key handling identical to probe_v107_replay.py: runtime parse from the local
handover doc, redaction on everything persisted, zero key bytes on disk.
"""
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "diagnostic-absorb-exp" / "scripts"))
from common import URL, load_key, make_redactor, write_json  # noqa: E402

sys.path.insert(0, str(HERE / "actor-merged-v3"))
from app.services.deepseek_judge import _curl_response, _parse_sse_events  # noqa: E402

FROZEN_REQUEST = (ROOT / "output-p6wave1-v107" / "T013" / "H14" / "invocations"
                  / "78af8ca01b734b679e4a70fb4252c9c8" / "request.json")
TIMEOUT = 600


def census(raw):
    counts, last_event = {}, None
    for name, _ in _parse_sse_events(raw):
        counts[name] = counts.get(name, 0) + 1
        last_event = name
    return counts, last_event


def main():
    redact = make_redactor()
    key = load_key()
    frozen = FROZEN_REQUEST.read_bytes()
    report = {
        "schema": "optimization-stream-transport-v1/probe-differential/v1",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "frozen_request_sha256": __import__("hashlib").sha256(frozen).hexdigest(),
        "calls": [],
    }
    write_json(HERE / "probe-differential.json", report)

    # ---- Call A: control, v107-exact non-stream via v3 transport (stream=False)
    started = time.monotonic()
    call = {"call": "A-control-nonstream-v107-exact"}
    try:
        wire = _curl_response(URL, frozen, key, TIMEOUT, stream=False)
        call.update(outcome="WIRE_RECEIVED", http_status=wire.status,
                    response_bytes=len(wire), duration_s=round(time.monotonic() - started, 3))
        try:
            document = json.loads(bytes(wire))
            call["stop_reason"] = document.get("stop_reason")
            call["usage_output_tokens"] = (document.get("usage") or {}).get("output_tokens")
        except ValueError:
            call["json_parse"] = False
    except Exception as error:
        call.update(outcome=type(error).__name__,
                    duration_s=round(time.monotonic() - started, 3),
                    error=redact(str(error)[:300]))
        try:
            call["http_status"] = error.code
        except AttributeError:
            pass
        raw = getattr(error, "raw", b"") or b""
        call["partial_raw_bytes"] = len(raw)
        if raw:
            (HERE / "fixtures" / "control-nonstream-partial.bin").write_bytes(raw)
    report["calls"].append(call)
    write_json(HERE / "probe-differential.json", report)
    print(json.dumps(call), flush=True)

    # ---- Call B: stream via v3 transport with partial-wire capture
    body = frozen.replace(b'"stream":false', b'"stream":true')
    started = time.monotonic()
    call = {"call": "B-stream-v3-partial-capture"}
    try:
        wire = _curl_response(URL, body, key, TIMEOUT, stream=True)
        call.update(outcome="WIRE_RECEIVED", http_status=wire.status,
                    response_bytes=len(wire), duration_s=round(time.monotonic() - started, 3))
        raw = bytes(wire)
    except Exception as error:
        call.update(outcome=type(error).__name__,
                    duration_s=round(time.monotonic() - started, 3),
                    error=redact(str(error)[:300]))
        try:
            call["http_status"] = error.code
        except AttributeError:
            pass
        raw = getattr(error, "raw", b"") or b""
        call["partial_raw_bytes"] = len(raw)
    if raw:
        (HERE / "fixtures" / "stream-partial.sse.bin").write_bytes(raw)
        counts, last_event = census(raw)
        call["sse_event_census_partial"] = counts
        call["last_event_seen"] = last_event
        # how much assistant text had already arrived?
        text_len = sum(len(d.get("text", "")) for _, d in _parse_sse_events(raw)
                       if d and d.get("delta", {}).get("type") == "text_delta")
        think_len = sum(len(d.get("thinking", "")) for _, d in _parse_sse_events(raw)
                        if d and d.get("delta", {}).get("type") == "thinking_delta")
        call.update(partial_text_chars=text_len, partial_thinking_chars=think_len)
    report["calls"].append(call)
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    write_json(HERE / "probe-differential.json", report)
    print(json.dumps(call), flush=True)


if __name__ == "__main__":
    main()
