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
    parser.add_argument('--exclude-audio', action='store_true', help='Freeze audio outside scoring, matching all public specifications')
    parser.add_argument('--scope-exclusions', type=Path,
                        help='Caller-reviewed JSON list: checkpoint/source_quote/reason/optional retained_quotes')
    parser.add_argument('--legacy-public-scope-certificates', type=Path,
                        help='Caller-reviewed hash-bound JSON certificate list for unchanged legacy public specifications with empty audio scope')
    parser.add_argument('--harness', default='codex+gpt-6-astra')
    parser.add_argument('--timeout', type=int, default=1500)
    parser.add_argument('--max-attempts', type=int, default=2)
    args = parser.parse_args()
    if args.scope_exclusions and not args.exclude_audio:
        parser.error('--scope-exclusions requires --exclude-audio')
    request = json.loads(args.input.read_text(encoding="utf-8-sig"))
    if args.exclude_audio:
        scope = {'exclude_audio': True, 'exclusions': json.loads(args.scope_exclusions.read_text(encoding="utf-8-sig"))
                 if args.scope_exclusions else []}
        if 'evaluation_scope' in request and request['evaluation_scope'] != scope:
            parser.error('CLI scope differs from input evaluation_scope')
        request['evaluation_scope'] = scope
    result = asyncio.run(author_hidden_atomic(request,
        [json.loads(p.read_text(encoding="utf-8-sig")) for p in args.public_specifications], args.output,
        harness_id=args.harness, timeout=args.timeout, max_attempts=args.max_attempts,
        legacy_public_scope_certificates=json.loads(args.legacy_public_scope_certificates.read_text(encoding="utf-8-sig"))
            if args.legacy_public_scope_certificates else None))
    print(json.dumps({'status': result['status'], 'parents': len(result['draft']['parents']),
                      'readiness': result['readiness']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
