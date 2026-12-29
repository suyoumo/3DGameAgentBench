"""Compare scoring requests with archived round prompts before interpreting scores.

This is a provenance/difference report, not a semantic equivalence judge. Package
prompts do not prove the complete wire prompt or every instruction seen by a model.
"""
from collections import Counter, defaultdict
import difflib
import hashlib
import json
from pathlib import Path


ORIGINAL_MARKER = '# Original round request\n\n'


def sha(content):
    return hashlib.sha256(content).hexdigest()


def normalize(text):
    return text.replace('\r\n', '\n').strip()


def archived_prompts(package):
    """Read either authoring packages or prompt-only archive exports, with hashes."""
    archive = not (package / 'rounds-and-scoring.json').is_file()
    inventory_path = package / ('export-manifest.json' if archive else 'manifest.json')
    inventory_bytes = inventory_path.read_bytes()
    inventory = json.loads(inventory_bytes)
    files = []

    def verified(name):
        path = package / name
        content = path.read_bytes()
        entries = [x for x in inventory['files'] if x['path'] == name]
        if len(entries) != 1 or entries[0]['sha256'] != sha(content):
            raise ValueError(f'archived prompt missing from package manifest or hash mismatch: {name}')
        files.append({'path': str(path), 'sha256': sha(content)})
        return content

    if archive:
        run = json.loads(verified('run-manifest.json'))
        rounds = []
        for item in run['inputs'][inventory['task']]['prompts']:
            content = verified(f"artifacts/round{item['round']:02d}_prompt.md")
            if sha(content) != item['sha256']:
                raise ValueError('archived prompt differs from original run manifest')
            rounds.append({'position': item['round'] - 1, 'prompt': content.decode('utf-8-sig')})
    else:
        rounds = json.loads(verified('rounds-and-scoring.json'))['rounds']
    return rounds, {'archived_prompt_files': files, 'package_manifest_path': str(inventory_path),
                    'package_manifest_sha256': sha(inventory_bytes)}


def audit_run_inputs(jobs):
    if len({j['id'] for j in jobs}) != len(jobs):
        raise ValueError('duplicate input job ID')
    rows = []
    groups = defaultdict(list)
    for job in jobs:
        row = {k: job[k] for k in ('id', 'task', 'model', 'checkpoint')}
        row.update(status='unverified', issues=[], wire_prompt_verified=False)
        rows.append(row)
        try:
            request_path = Path(job['input']).resolve()
            request_bytes = request_path.read_bytes()
            request = json.loads(request_bytes)
            if request['checkpoint'] != job['checkpoint']:
                raise ValueError('request checkpoint differs from job')
            if job.get('input_sha256') and job['input_sha256'] != sha(request_bytes):
                raise ValueError('registered scoring request changed')
            source = Path(job['source']).resolve()
            package = (Path(job['package_root']).resolve() if job.get('package_root') else
                       next((p for p in [source, *source.parents]
                             if (p / 'rounds-and-scoring.json').is_file()), None))
            if package is None:
                raise ValueError('no archived package prompt; supply package_root for staged inputs')
            archived_rounds, provenance = archived_prompts(package)
            round_map = {}
            for item in archived_rounds:
                cp = item['position'] + 1  # Package positions are zero-based.
                if cp in round_map:
                    raise ValueError('duplicate archived round position')
                round_map[cp] = item
            comparisons = []
            for original in [*request.get('history', []), request]:
                cp = original['checkpoint']
                if cp not in round_map:
                    raise ValueError(f'archived round {cp} is missing')
                full_prompt = normalize(round_map[cp]['prompt'])
                if full_prompt.count(ORIGINAL_MARKER) > 1:
                    raise ValueError('ambiguous original-request boundary')
                wrapper, separator, core = full_prompt.partition(ORIGINAL_MARKER)
                core = normalize(core if separator else full_prompt)
                expected = normalize(original['task_prompt'])
                comparisons.append({'checkpoint': cp, 'current': cp == job['checkpoint'],
                    'matches': core == expected,
                    'archived_prompt_sha256': sha(full_prompt.encode()),
                    'archived_request_sha256': sha(core.encode()),
                    'scoring_prompt_sha256': sha(expected.encode()),
                    'wrapper': wrapper if separator else '',
                    'diff': '\n'.join(difflib.unified_diff(core.splitlines(), expected.splitlines(),
                        fromfile='archived-round-request', tofile='scoring-request', lineterm=''))})
            row.update(status='matches' if all(x['matches'] for x in comparisons) else 'differs',
                package_root=str(package), request_path=str(request_path),
                request_sha256=sha(request_bytes), comparisons=comparisons, **provenance)
            groups[(job['task'], job['checkpoint'])].append(row)
        except (OSError, ValueError, KeyError, TypeError) as error:
            row['issues'].append(str(error))
    cohorts = []
    for (task, cp), members in sorted(groups.items()):
        cohorts.append({'task': task, 'checkpoint': cp, 'job_ids': [r['id'] for r in members],
            'archived_request_versions': len({r['comparisons'][-1]['archived_request_sha256'] for r in members}),
            'archived_full_prompt_versions': len({r['comparisons'][-1]['archived_prompt_sha256'] for r in members}),
            'all_requests_match': all(r['status'] == 'matches' for r in members)})
    return {'status': 'INPUT_PROVENANCE_AUDIT', 'counts': dict(Counter(r['status'] for r in rows)),
        'jobs': rows, 'cohorts': cohorts, 'formal_ranking_ready': False,
        'policy': 'Compare archived current AND historical prompts with scoring inputs. Only the explicit batch prefix is separated; operator suffixes remain. Differences require attribution, not automatic deletion, score adjustment or candidate failure. Matching text does not prove identical runtime conditions, full wire prompts or semantic quality. Preserve package hashes and separately report delivery/environment conditions.'}
