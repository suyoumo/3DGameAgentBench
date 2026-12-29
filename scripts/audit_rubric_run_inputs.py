"""Audit a game-input manifest against each candidate's archived round prompts."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design.input_audit import audit_run_inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True,
                        help='JSON jobs: id/task/model/checkpoint/input/source; optional package_root for staged sources')
    parser.add_argument('--output', type=Path, required=True, help='New report file; never overwrites old evidence')
    args = parser.parse_args()
    result = audit_run_inputs(json.loads(args.manifest.read_text(encoding="utf-8-sig"))['jobs'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({'status': result['status'], 'counts': result['counts'], 'output': str(args.output)}))


if __name__ == '__main__':
    main()
