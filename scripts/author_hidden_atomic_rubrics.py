"""Generate final-round hidden parents and atoms against frozen public tables."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design.hidden_authoring import author_hidden_atomic


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True, help='DesignRequest with all rounds; optional five-candidate or explicit three_candidate_exploratory evidence')
    parser.add_argument('--public-specifications', type=Path, nargs='+', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--harness', default='codex+gpt-6.1-sol')
    parser.add_argument('--timeout', type=int, default=1500)
    parser.add_argument('--max-attempts', type=int, default=2)
    args = parser.parse_args()
    result = asyncio.run(author_hidden_atomic(json.loads(args.input.read_text()),
        [json.loads(p.read_text()) for p in args.public_specifications], args.output,
        harness_id=args.harness, timeout=args.timeout, max_attempts=args.max_attempts))
    print(json.dumps({'status': result['status'], 'parents': len(result['draft']['parents']),
                      'readiness': result['readiness']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
