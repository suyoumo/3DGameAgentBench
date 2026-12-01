"""Build a deterministic native-key action plan from frozen rubric atoms."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from app.services.plan_visual_actions import (  # noqa: E402,F401
    ARROW_ALIASES,
    CLAUSE_DELIMITERS,
    DEFAULT_HOLD_MS,
    DIGIT_LIST_RE,
    DIGIT_NAMED_RE,
    DIGIT_SUFFIX_RE,
    DIRECTION_LIST,
    DIRECTION_RE,
    DURATION_RE,
    HOLD_RE,
    MAX_ACTIONS,
    NAMED_KEY_ALIASES,
    NAMED_KEY_RE,
    NEGATIVE_RE,
    POSITIVE_RE,
    QUANTITY_CONTEXT_RE,
    RELEASE_RE,
    REVERSE_DIRECTION_RE,
    SCHEMA,
    SINGLE_KEY_GROUP_RE,
    SINGLE_KEY_PREFIX_RE,
    SINGLE_KEY_RE,
    SINGLE_KEY_SUFFIX_RE,
    TAP_RE,
    UNICODE_ARROW_RE,
    UNMAPPED_ACQUISITION_RE,
    WAIT_RE,
    WASD_RE,
    _add_action,
    _clause_bounds,
    _contract_texts,
    _duration_ms,
    _hold_ms,
    _is_explicit_single_key,
    _is_negated,
    _key_actions,
    _key_mentions,
    _merge_metadata,
    _repeat_count,
    _unsupported_sequence,
    plan_visual_actions,
)
from app.services.plan_visual_actions import __all__ as _LIB_ALL  # noqa: E402

__all__ = [*_LIB_ALL, "main"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specification", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raw = args.specification.read_bytes()
    spec = json.loads(raw.decode("utf-8-sig"))
    plan = plan_visual_actions(spec, hashlib.sha256(raw).hexdigest())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: plan[key] for key in
                      ("action_count", "uncovered_count", "truncated", "plan_sha256")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
