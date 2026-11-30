"""Judge one atom from an agent transcript: two independent calls, agreement recorded.

    python scripts/judge_agent_evidence.py <transcript dir> --atom <atom id> --expected "<text>"

The transcript's cited evidence is the only material; the agent's own claim is included as a
claim, never as proof. Two calls are made and the caller can compare them.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from app.services.deepseek_judge import invoke_deepseek_json  # noqa: E402

PROMPT = """Judge exactly one atomic claim from HOST-CAPTURED evidence.

Claim to judge: {expected}
The agent's own words (not proof): {claim}

Evidence entries (state dumps and/or screenshot paths captured by the host):
{evidence}

Rules: judge only what the evidence shows. If the evidence cannot establish the claim, answer
UNKNOWN with the missing piece. Never infer from the agent's confidence.

Return JSON: {{"verdict":"PASS"|"FAIL"|"UNKNOWN","reason":"one sentence"}}"""


def evidence_text(transcript: dict, limit: int = 6) -> str:
    lines = []
    for entry in transcript.get("ledger") or []:
        payload = entry.get("payload") or {}
        if entry.get("kind") == "frame":
            lines.append(f"- {entry['id']} frame {entry['frame']} screenshot {payload.get('path')}")
        else:
            lines.append(f"- {entry['id']} frame {entry['frame']} state {json.dumps(payload, ensure_ascii=False)[:300]}")
    return "\n".join(lines[-limit:]) or "(none)"


def main() -> None:
    import os
    os.environ.setdefault("JUDGE_MAX_OUTPUT_TOKENS", "16384")
    parser = argparse.ArgumentParser()
    parser.add_argument("transcript_dir", type=Path)
    parser.add_argument("--atom", required=True)
    parser.add_argument("--expected", required=True)
    parser.add_argument("--model", default="MiniMax-M3.1-Flash")
    parser.add_argument("--calls", type=int, default=2)
    args = parser.parse_args()

    transcript = json.loads((args.transcript_dir / "transcript.json").read_text())
    submission = transcript.get("submission") or {}
    prompt = (PROMPT.replace("{expected}", args.expected)
              .replace("{claim}", str(submission.get("claim") or "(none)"))
              .replace("{evidence}", evidence_text(transcript)))
    work = args.transcript_dir / "judge"
    work.mkdir(parents=True, exist_ok=True)
    cited = {str(cite) for cite in (submission.get("cites") or [])}
    images = []
    for entry in transcript.get("ledger") or []:
        if entry.get("kind") != "frame" or entry.get("id") not in cited:
            continue
        path = Path(str((entry.get("payload") or {}).get("path") or ""))
        if path.is_file():
            images.append(path)
    prompt = prompt.replace("Evidence entries", f"Attached screenshots: {len(images)}\nEvidence entries")
    verdicts = []
    for index in range(args.calls):
        value = invoke_deepseek_json(work, prompt, f"judge-{index + 1}", args.model, 300, images)
        verdicts.append({"verdict": value.get("verdict"), "reason": value.get("reason")})
    agree = len({row["verdict"] for row in verdicts}) == 1 if verdicts else False
    (args.transcript_dir / "judgment.json").write_text(json.dumps(
        {"atom": args.atom, "verdicts": verdicts, "all_state_agreement": agree},
        ensure_ascii=False, indent=1))
    print(json.dumps({"atom": args.atom, "verdicts": verdicts, "agreement": agree},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
