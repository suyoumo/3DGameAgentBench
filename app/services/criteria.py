import json
import logging
import re

import httpx

from app.config import settings

log = logging.getLogger(__name__)

CRITERIA_PROMPT = """You are an expert evaluator of Three.js 3D scenes and games. Given a user prompt describing a Three.js scene/game to build, generate a list of evaluation criteria that can be automatically verified.

Each criterion must have:
- "id": a short snake_case identifier
- "description": human-readable description of what to check
- "check_type": one of "scene_graph", "interaction", "visual"
  - "scene_graph": can be verified by inspecting the Three.js scene object via JavaScript (e.g., checking scene.children, geometries, materials, lights)
  - "interaction": can be verified by simulating keyboard/mouse input and checking state changes
  - "visual": requires visual inspection (screenshot analysis)
- "verification_hint": specific instructions for automated verification. For scene_graph, provide the JavaScript expression to evaluate. For interaction, describe the input sequence and expected state change. For visual, describe what to look for in the screenshot.

Generate 4-8 criteria that comprehensively cover the user's requirements. Focus on functional requirements, not aesthetics.

User prompt: {prompt}

Respond with ONLY a JSON array of criteria objects, no markdown formatting, no explanation."""


def _extract_json_array(text: str) -> list[dict] | None:
    """Robustly extract a JSON array from LLM output."""
    text = text.strip()

    # Remove markdown code fences
    if text.startswith("```"):
        text = re.sub(r"^```\w*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
        text = text.strip()

    # Try direct parse
    try:
        result = json.loads(text)
        if isinstance(result, list):
            return result
    except json.JSONDecodeError:
        pass

    # Find JSON array boundaries more carefully
    # Look for the outermost [ ... ] that contains "criterion" or "id"
    bracket_depth = 0
    start = -1
    for i, ch in enumerate(text):
        if ch == '[':
            if bracket_depth == 0:
                start = i
            bracket_depth += 1
        elif ch == ']':
            bracket_depth -= 1
            if bracket_depth == 0 and start >= 0:
                candidate = text[start:i+1]
                try:
                    result = json.loads(candidate)
                    if isinstance(result, list) and len(result) > 0:
                        return result
                except json.JSONDecodeError:
                    continue

    return None


def _validate_criteria(criteria: list) -> list[dict]:
    """Validate and normalize criteria entries."""
    valid = []
    for i, c in enumerate(criteria):
        if not isinstance(c, dict):
            continue
        cid = c.get("id") or f"criterion_{i}"
        desc = c.get("description") or c.get("desc") or ""
        check_type = c.get("check_type") or c.get("type") or "scene_graph"
        if check_type not in ("scene_graph", "interaction", "visual"):
            check_type = "scene_graph"
        hint = c.get("verification_hint") or c.get("hint") or ""
        if desc:  # Skip entries with no description
            valid.append({
                "id": str(cid),
                "description": str(desc),
                "check_type": check_type,
                "verification_hint": str(hint),
            })
    return valid


async def generate_criteria(prompt: str, judge_model: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{settings.cliproxy_base_url}/chat/completions",
            headers={"Authorization": f"Bearer {settings.cliproxy_api_key}"},
            json={
                "model": judge_model,
                "messages": [
                    {"role": "user", "content": CRITERIA_PROMPT.format(prompt=prompt)},
                ],
                "stream": False,
            },
        )
        resp.raise_for_status()
        data = resp.json()

    choices = data.get("choices", [])
    if not choices:
        raise ValueError("LLM returned empty choices array")

    content = choices[0].get("message", {}).get("content", "")
    if not content:
        raise ValueError("LLM returned empty content")

    criteria = _extract_json_array(content)
    if criteria is None:
        log.warning(f"Failed to parse criteria from LLM output: {content[:200]}")
        raise ValueError(f"Could not parse criteria JSON from model response")

    validated = _validate_criteria(criteria)
    if not validated:
        raise ValueError("No valid criteria after validation")

    log.info(f"Generated {len(validated)} criteria from {len(criteria)} raw entries")
    return validated
