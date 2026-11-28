"""Visual assertion pass: fixed-point screenshots plus a yes/no judgment, no scene plan.

Why this exists
---------------
14% of the labelled atoms are pure appearance checks ("the scoreboard region highlights", "the
banner reads GAME POINT", "the cat's shadow is under 20% of frame height"). The general pipeline
pays for a plan, an audit, a full runtime and two judgments for those, and the most common failure
reason in the old data is literally ``screenshot_of_required_state_missing`` — the screenshot was
never taken at the moment that mattered.

This pass does one thing: at a scripted point in the run, take a screenshot, and ask a vision
model a single falsifiable yes/no question built from the atom's own text. It never claims to
measure continuous motion (that is the frame-series pass) and never guesses.

Budget note: measured at 960x540 JPEG, a screenshot is ~90-150 KB base64 and a yes/no answer costs
well under 1k tokens, so per-atom cost is two orders of magnitude below a full scene evaluation.
"""
from __future__ import annotations

VISUAL_PROMPT = """You judge ONE visual requirement of a browser game from ONE screenshot.

Answer only what the requirement asks. If the screenshot does not show the required region or the
required moment, answer "unknown" with what is missing -- do not guess, and do not infer motion or
behaviour that a single frame cannot show.

Requirement (verbatim from the rubric): {check}
Context (the parent rubric it belongs to): {parent_text}
What the evidence must show: {expect}

Reply with JSON only:
{{"answer": "yes" | "no" | "unknown",
 "what_is_visible": "one sentence describing only what is on screen",
 "missing": "what would be needed to decide (empty when answer is yes/no)",
 "confidence": "high" | "medium" | "low"}}"""


def visual_prompt(*, check: str, parent_text: str = "", expect: str = "") -> str:
    return VISUAL_PROMPT.format(check=check, parent_text=(parent_text or "")[:800], expect=(expect or "")[:400])


def verdict_from_answer(answer: dict, *, atom_says_present: bool = True) -> dict:
    """Map a yes/no/unknown answer onto the atom's PASS/FAIL/UNKNOWN vocabulary.

    ``atom_says_present`` is the polarity of the requirement: most visual atoms ask "does X appear",
    so yes -> PASS. An atom phrased as "X must not appear" sets it False and the mapping flips;
    getting this wrong would silently invert a whole family, so callers must pass it explicitly.
    """
    value = (answer or {}).get("answer")
    confidence = (answer or {}).get("confidence")
    if value not in {"yes", "no", "unknown"}:
        return {"status": "UNKNOWN", "unknown_reason": "invalid_visual_answer",
                "reasoning": f"vision model did not answer yes/no/unknown: {value!r}"}
    if value == "unknown":
        return {"status": "UNKNOWN", "unknown_reason": "insufficient_visual_evidence",
                "reasoning": (answer.get("missing") or "the screenshot does not show the required state")[:400]}
    satisfied = (value == "yes") == atom_says_present
    # Low confidence on a decisive answer is kept, but flagged so aggregation can weight it.
    return {"status": "PASS" if satisfied else "FAIL",
            "reasoning": f"vision: {value} (confidence {confidence}); visible: "
                         f"{(answer.get('what_is_visible') or '')[:300]}",
            "visual_confidence": confidence}


__all__ = ["VISUAL_PROMPT", "visual_prompt", "verdict_from_answer"]
