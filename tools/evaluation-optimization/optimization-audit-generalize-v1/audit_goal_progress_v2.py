"""HardBench37 goal-progress audit, generalized engine (v2).

Reproduces the v1 selection pipeline for the frozen 37-task history while
removing every hardcoded output->manifest mapping:

  * Layer membership (which historical batches belong to which priority layer,
    in which order) comes from an external plan JSON exported from v1 --
    audit-layer-plan-hardbench37-v1.json (see export_layer_plan.py).
  * Every manifest binding is resolved at runtime from the output directory's
    frozen-batch.json manifest_sha256 (content-addressed; sibling manifests and
    name conventions remain as fallbacks), so mappings never need code edits.
  * Output directories the plan does not know are discovered automatically.
    Only post-cutoff FINISHED batches with matching orchestrator publication
    approval can enter official continuation or resource accounting.
  * The closure appendix (main-ruling.json) is auto-loaded when present.
  * Quality-hold / rubric-overlay registries stay external-file driven; the
    plan pins their historical filenames as data.
  * goal-progress.json output stays schema-compatible with v1; v2 only adds
    new report fields (audit_engine, discovery, discovered_* sections,
    closure_main_ruling).

Downstream guard/validator code is kept verbatim from v1 and consumes the
same module-level constant NAMES, now plan/discovery-built instead of literal.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

ROOT = Path(os.environ.get('HARDBENCH_AUDIT_ROOT') or Path(__file__).resolve().parent.parent).resolve()
DEFAULT_PLAN_PATH = Path(__file__).resolve().parent / 'audit-layer-plan-hardbench37-v1.json'
LAYER_PLAN_SCHEMA = 'hardbench37-audit-layer-plan/v2'
MAIN_RULING_SCHEMA = 'hardbench37-batch-terminal-main-ruling/v1'
APPROVAL_NAME = 'publication-approval.json'
APPROVAL_SCHEMA = 'hardbench37-publication-approval/v1'
ADJUDICATION_SCHEMA = 'batch-orchestrator-adjudication/v1'
GOAL_PROGRESS_NAME = 'goal-progress.json'
GOAL_PROGRESS_HISTORY = 'goal-progress-history'
GOAL_PROGRESS_LOCK = '.goal-progress.lock'
FROZEN_RESOURCE_REPORT = DEFAULT_PLAN_PATH.with_name('goal-progress-v2-run.json')
FROZEN_RESOURCE_REPORT_SHA256 = '3728c7cbc10095eb567937bca273d2f1fc3a01607e8e10d6374ba6acb996b55d'
INVALID_BATCH = (ValueError, KeyError, OSError, TypeError, AttributeError, RuntimeError)
_AUDIT_EVIDENCE = ContextVar('audit_evidence', default=None)


def read(path):
    return json.loads(_read_bytes(path))


class PublicationEvidence(NamedTuple):
    manifest: Path
    manifest_sha256: str
    files: dict


class PublicationEvidenceChanged(ValueError):
    """A batch already admitted to this audit no longer matches its approval."""


def _evidence_scope(path):
    evidence = _AUDIT_EVIDENCE.get()
    if not evidence:
        return None, None
    path = Path(os.path.abspath(path))
    for output in (path, *path.parents):
        if output in evidence:
            return evidence[output], path.relative_to(output)
    return None, None


@contextmanager
def _regular_file(path):
    # Do not follow a substituted symlink or block on a substituted FIFO.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f'Non-regular publication artifact: {path}')
        yield stream


def _regular_bytes(path):
    with _regular_file(path) as stream:
        return stream.read()


@contextmanager
def _publication_reads(discovery):
    token = _AUDIT_EVIDENCE.set(discovery['evidence'])
    try:
        yield
    finally:
        _AUDIT_EVIDENCE.reset(token)


def _read_bytes(path):
    path = Path(path)
    binding, relative = _evidence_scope(path)
    expected = None
    if binding is not None:
        expected = binding.files.get(relative.as_posix())
        if expected is None:
            raise PublicationEvidenceChanged(f'Unapproved publication evidence: {path}')
    else:
        for item in (_AUDIT_EVIDENCE.get() or {}).values():
            if Path(os.path.abspath(path)) == item.manifest:
                expected = item.manifest_sha256
                break
    if expected is None:
        return path.read_bytes()
    try:
        if Path(os.path.abspath(path)) != path.resolve():
            raise ValueError(f'Linked publication evidence: {path}')
        raw = _regular_bytes(path)
    except (OSError, ValueError) as error:
        raise PublicationEvidenceChanged(f'Cannot read approved publication evidence: {path}') from error
    if hashlib.sha256(raw).hexdigest() != expected:
        raise PublicationEvidenceChanged(f'Publication evidence changed while reading: {path}')
    return raw


def _evidence_glob(directory, pattern):
    binding, relative = _evidence_scope(directory)
    if binding is None:
        return directory.glob(pattern)
    prefix = '' if relative == Path('.') else relative.as_posix() + '/'
    # Match against approved membership, not the mutable directory listing.
    recursive = pattern.startswith('**/')
    suffix = pattern.removeprefix('**/')
    return (directory / tail for name in binding.files if name.startswith(prefix)
            for tail in (name[len(prefix):],) if Path(tail).match(suffix)
            and (recursive or '/' not in tail))


def _evidence_exists(path):
    binding, relative = _evidence_scope(path)
    return relative.as_posix() in binding.files if binding is not None else path.exists()


def _resolve_evidence(path):
    resolved = path.resolve()
    if _evidence_scope(path)[0] is not None and Path(os.path.abspath(path)) != resolved:
        raise PublicationEvidenceChanged(f'Linked publication evidence: {path}')
    return resolved


# ---------------------------------------------------------------- layer plan


def load_layer_plan(path=None):
    plan_path = Path(path) if path else DEFAULT_PLAN_PATH
    plan = read(plan_path)
    if plan.get('schema') != LAYER_PLAN_SCHEMA:
        raise ValueError(f'Unexpected layer plan schema: {plan_path}')
    if Path(plan['root']).resolve() != ROOT.resolve():
        raise ValueError(f'Layer plan root does not match the evaluation root: {plan_path}')
    return plan_path, plan


PLAN_PATH, PLAN = load_layer_plan(os.environ.get('HARDBENCH_AUDIT_LAYER_PLAN'))
_PLAN_LAYERS = {layer['name']: layer for layer in PLAN['layers']}
CONTINUATION_JSON_PARSER = ROOT / PLAN['continuation_parser']['path']
CONTINUATION_JSON_PARSER_SHA256 = PLAN['continuation_parser']['sha256']
T095_REPAIR_ROOT = Path(next(
    entry['root'] for entry in PLAN['extra_roots'] if entry['name'] == 't095_repair'))
BASE_OUTPUTS = list(PLAN['base_outputs'])
NEW_BATCH_CUTOFF = PLAN['new_batch_policy']['cutoff']


def _read_pinned_continuation_parser():
    source = CONTINUATION_JSON_PARSER.read_bytes()
    if hashlib.sha256(source).hexdigest() != CONTINUATION_JSON_PARSER_SHA256:
        raise ValueError(f'Continuation provider/parser mismatch: frozen envelope parser changed: '
                         f'{CONTINUATION_JSON_PARSER}')
    return source


def _manifest_sha_index():
    """Index every candidate manifest file in the evaluation roots by sha256."""
    index = {}
    for base in (ROOT, T095_REPAIR_ROOT):
        for pattern in ('manifest-*.json', '*/manifest*.json', '*/*/manifest*.json',
                        '*/*/*/manifest*.json', '*/manifest.json', '*/*/manifest.json'):
            for path in base.glob(pattern):
                if path.is_file() and not path.is_symlink():
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    index.setdefault(digest, []).append(path)
    for paths in index.values():
        paths.sort(key=lambda path: (len(path.parts), str(path)))
    return index


MANIFEST_INDEX = _manifest_sha_index()


def resolve_manifest(output, label=None):
    """Bind an output directory to its manifest without a hardcoded mapping.

    Strategies, in order: frozen-batch.json manifest_sha256 (content address),
    co-located sibling manifest.json, then v1's shard/task name conventions.
    Identical-content manifests are interchangeable, so among sha hits the
    shallowest deterministic path wins.
    """
    output = Path(output)
    label = label or output.name
    frozen = None
    frozen_path = output / 'frozen-batch.json'
    if frozen_path.is_file():
        frozen = read(frozen_path)
        digest = frozen.get('manifest_sha256')
        if isinstance(digest, str) and MANIFEST_INDEX.get(digest):
            return MANIFEST_INDEX[digest][0]
    sibling = output.parent / 'manifest.json'
    if sibling.is_file() and not sibling.is_symlink():
        sibling_digest = hashlib.sha256(sibling.read_bytes()).hexdigest()
        if frozen is None or frozen.get('manifest_sha256') in (None, sibling_digest):
            return sibling
    if output.parent == ROOT and output.name.startswith('output-'):
        name = output.name[len('output-'):]
        candidates = [ROOT / ('manifest-' + name + '.json')]
        if output.name.startswith('output-shard-'):
            candidates.append(ROOT / ('manifest-shard-%02d.json' % int(output.name.split('-')[2])))
        elif output.name.startswith('output-t'):
            candidates.append(ROOT / ('manifest-' + output.name.split('-')[1] + '.json'))
        for candidate in candidates:
            if candidate.is_file():
                return candidate
    frozen_sha = frozen.get('manifest_sha256') if frozen else None
    raise ValueError(
        f'No manifest binding discovered for {label}: {output} '
        f'(frozen manifest_sha256={frozen_sha!r})')


def _plan_path(name):
    path = Path(name)
    return path if path.is_absolute() else ROOT / path


def _layer_mapping(layer):
    return {_plan_path(name): resolve_manifest(_plan_path(name)) for name in layer['outputs']}


STEP_OUTPUTS = _layer_mapping(_PLAN_LAYERS['step_v8'])
MINIMAX_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_v10'])
MINIMAX_RECOVERY_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_v11'])
MINIMAX_RECOVERY_PRIORITY_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_v11_priority'])
MINIMAX_PARTIAL_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_v12'])
MINIMAX_JUDGMENT_PRIORITY_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_judgment_priority'])
MINIMAX_T097_V27_LINEAGE_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_t097_v27_lineage'])
MINIMAX_FRESH_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_fresh_v15'])
MINIMAX_FRESH_PRIORITY_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_fresh_v21_priority'])
MINIMAX_FAILED_V27_PRIORITY_OUTPUTS = _layer_mapping(_PLAN_LAYERS['minimax_failed_v27_priority'])
MINIMAX_INFRASTRUCTURE_V28_PRIORITY_OUTPUTS = _layer_mapping(
    _PLAN_LAYERS['minimax_infrastructure_v28_priority'])
MINIMAX_TARGETED_V29_PRIORITY_OUTPUTS = _layer_mapping(
    _PLAN_LAYERS['minimax_targeted_v29_priority'])
MINIMAX_INFRASTRUCTURE_V30_PRIORITY_OUTPUTS = _layer_mapping(
    _PLAN_LAYERS['minimax_infrastructure_v30_b_priority'])
for _version in ('v33', 'v34', 'v35', 'v36', 'v37', 'v38', 'v40', 'v45'):
    _constant = 'MINIMAX_TARGETED_' + _version.upper() + '_PRIORITY_OUTPUTS'
    globals()[_constant] = _layer_mapping(_PLAN_LAYERS['minimax_targeted_' + _version + '_priority'])
STEP_ZERO_VOTE_PRIORITY_OUTPUTS = _layer_mapping(_PLAN_LAYERS['step_zero_vote_v24_priority'])
STEP_ZERO_VOTE_HISTORICAL_OUTPUTS = _layer_mapping(_PLAN_LAYERS['step_zero_vote_v23_historical'])
CONTINUATION_OUTPUTS = _layer_mapping(_PLAN_LAYERS['continuation'])
T095_PRIORITY_OUTPUTS = tuple(
    (entry['name'],
     {_plan_path(name): resolve_manifest(_plan_path(name), entry['name'] + '/' + name)
      for name in entry['outputs']},
     frozenset((task, parent) for task, parent in entry['allowed_parents']))
    for entry in _PLAN_LAYERS['t095_priority']['entries'])

_resource_only = PLAN['resource_only']
STEP_T092_HISTORICAL_RESOURCE_OUTPUTS = {
    _plan_path(p) for p in _resource_only['STEP_T092_HISTORICAL_RESOURCE_OUTPUTS']}
STEP_T100_HISTORICAL_RESOURCE_OUTPUTS = {
    _plan_path(p) for p in _resource_only['STEP_T100_HISTORICAL_RESOURCE_OUTPUTS']}
STEP_LATEST_HISTORICAL_RESOURCE_OUTPUTS = {
    _plan_path(p) for p in _resource_only['STEP_LATEST_HISTORICAL_RESOURCE_OUTPUTS']}
STEP_V36_ORIGINAL_RESOURCE_OUTPUTS = {
    _plan_path(p) for p in _resource_only['STEP_V36_ORIGINAL_RESOURCE_OUTPUTS']}
MINIMAX_T115_V36_HISTORICAL_RESOURCE_OUTPUTS = {
    _plan_path(p) for p in _resource_only['MINIMAX_T115_V36_HISTORICAL_RESOURCE_OUTPUTS']}
MINIMAX_V34_FAILED_RESOURCE_OUTPUTS = {
    _plan_path(p) for p in _resource_only['MINIMAX_V34_FAILED_RESOURCE_OUTPUTS']}
MINIMAX_V37_FAILED_RESOURCE_OUTPUTS = {
    _plan_path(p) for p in _resource_only['MINIMAX_V37_FAILED_RESOURCE_OUTPUTS']}
MINIMAX_INFRASTRUCTURE_V26_RESOURCE_OUTPUTS = {
    _plan_path(p) for p in _resource_only['MINIMAX_INFRASTRUCTURE_V26_RESOURCE_OUTPUTS']}

MINIMAX_FRESH_PRIORITY_SOURCE_AUDIT = _plan_path(PLAN['registries']['fresh_v21_source_audit'])
QUALITY_HOLD_REGISTRY = _plan_path(PLAN['registries']['quality_hold'])
SUPPLEMENTAL_QUALITY_HOLD_REGISTRY = _plan_path(PLAN['registries']['supplemental_quality_hold'])
REVIEWED_COVERAGE_HOLD_REGISTRY = _plan_path(PLAN['registries']['coverage_quality_hold'])
REVIEWED_SOURCEPROOF_HOLD_REGISTRY = _plan_path(PLAN['registries']['sourceproof_quality_hold'])
REVIEWED_H11_HOLD_REGISTRY = _plan_path(PLAN['registries']['h11_quality_hold'])
T151_COVERAGE_REVIEW_REPORT = _plan_path(PLAN['registries']['t151_coverage_review_report'])
T151_COVERAGE_REVIEW_ACTOR = Path(PLAN['registries']['t151_coverage_review_actor'])
EVENT_EVIDENCE_HOLD_REGISTRY = _plan_path(PLAN['registries']['event_evidence_hold'])
RUBRIC_CONTRACT_REVIEW_REGISTRIES = {
    (Path(name) if Path(name).is_absolute() else ROOT / name): field
    for name, field in PLAN['registries']['rubric_contract_review'].items()}
RUBRIC_FINAL_REVIEW_REGISTRIES = {}
for _final_name in PLAN['registries']['rubric_final_review']:
    _final_path = _plan_path(_final_name)
    _group_token = [token for token in _final_path.stem.split('-') if token.isdigit()]
    RUBRIC_FINAL_REVIEW_REGISTRIES[int(_group_token[0])] = _final_path
T121_H04_FINAL_REVIEW = _plan_path(PLAN['registries']['t121_h04_final_review'])
RUBRIC_CONTRACT_REVIEW_ACTIONS = tuple(PLAN['rubric_contract_review_actions'])

# Previously registered roots outside ROOT's direct output-* discovery scope.
REGISTERED_RESOURCE_OUTPUTS = (
    ROOT / 'prebuilt-t021-v20/output-H01',
    ROOT / 'prebuilt-t021-v20/output-H02-v3',
    *(output for _, mappings, _ in T095_PRIORITY_OUTPUTS for output in mappings),
)

# Every output directory the plan knows about (layers, base, resource-only,
# t095 entries) -- used to classify newly discovered batches as unknown.
PLAN_KNOWN_OUTPUTS = {
    *STEP_OUTPUTS, *STEP_ZERO_VOTE_PRIORITY_OUTPUTS, *STEP_ZERO_VOTE_HISTORICAL_OUTPUTS,
    *MINIMAX_OUTPUTS, *MINIMAX_RECOVERY_OUTPUTS, *MINIMAX_RECOVERY_PRIORITY_OUTPUTS,
    *MINIMAX_PARTIAL_OUTPUTS, *MINIMAX_JUDGMENT_PRIORITY_OUTPUTS,
    *MINIMAX_T097_V27_LINEAGE_OUTPUTS, *MINIMAX_FRESH_OUTPUTS,
    *MINIMAX_FRESH_PRIORITY_OUTPUTS, *MINIMAX_FAILED_V27_PRIORITY_OUTPUTS,
    *MINIMAX_INFRASTRUCTURE_V28_PRIORITY_OUTPUTS, *MINIMAX_TARGETED_V29_PRIORITY_OUTPUTS,
    *MINIMAX_INFRASTRUCTURE_V30_PRIORITY_OUTPUTS,
    *MINIMAX_TARGETED_V33_PRIORITY_OUTPUTS, *MINIMAX_TARGETED_V34_PRIORITY_OUTPUTS,
    *MINIMAX_TARGETED_V35_PRIORITY_OUTPUTS, *MINIMAX_TARGETED_V36_PRIORITY_OUTPUTS,
    *MINIMAX_TARGETED_V37_PRIORITY_OUTPUTS, *MINIMAX_TARGETED_V38_PRIORITY_OUTPUTS,
    *MINIMAX_TARGETED_V40_PRIORITY_OUTPUTS, *MINIMAX_TARGETED_V45_PRIORITY_OUTPUTS,
    *CONTINUATION_OUTPUTS,
    *(output for _, mappings, _ in T095_PRIORITY_OUTPUTS for output in mappings),
    *(ROOT / name for name in BASE_OUTPUTS),
    *STEP_T092_HISTORICAL_RESOURCE_OUTPUTS, *STEP_T100_HISTORICAL_RESOURCE_OUTPUTS,
    *STEP_LATEST_HISTORICAL_RESOURCE_OUTPUTS, *STEP_V36_ORIGINAL_RESOURCE_OUTPUTS,
    *MINIMAX_T115_V36_HISTORICAL_RESOURCE_OUTPUTS, *MINIMAX_V34_FAILED_RESOURCE_OUTPUTS,
    *MINIMAX_V37_FAILED_RESOURCE_OUTPUTS, *MINIMAX_INFRASTRUCTURE_V26_RESOURCE_OUTPUTS,
}


# ------------------------------------------------------- batch auto-discovery


def _walk_batch_dirs(base, max_depth=3):
    """Yield directories that carry a progress.json, pruning irrelevant trees.

    Direct children can have arbitrary names. Only batch-shaped top-level
    prefixes are traversed (output-, prebuilt-, pending-, diagnostic-, formal-);
    subdirectories are scanned up to
    max_depth so nested layouts such as pending-*/t018-c6-10/output and
    formal-step*/output-concurrent are discovered. A real batch always has
    both progress.json and frozen-batch.json, which also excludes runner unit
    test fixtures; symlinks are never followed.
    """
    prefixes = ('output-', 'prebuilt-', 'pending-', 'diagnostic-', 'formal-')
    base = base.resolve()
    stack = [(base, 0)]
    found = []
    while stack:
        directory, depth = stack.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            child = Path(entry.path)
            if (child / 'progress.json').is_file() and (child / 'frozen-batch.json').is_file():
                found.append(child)
            if depth < max_depth and (depth > 0 or entry.name.startswith(prefixes)):
                stack.append((child, depth + 1))
    return sorted(found, key=lambda path: str(path))


def _timestamp(value):
    if not isinstance(value, str):
        return None
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def _document(raw):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError('Duplicate JSON key in publication records')
        return value

    document = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(document, dict):
        raise ValueError('Expected a JSON object')
    return document


def _approved_path(approval, field):
    value = approval.get(field)
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError(f'Approval {field} must be a resolved absolute path')
    path = Path(value)
    if str(path.resolve()) != value:
        raise ValueError(f'Approval {field} must be a resolved absolute path')
    return path


def _excluded_evidence(relative):
    return relative == Path(APPROVAL_NAME) or relative.name == '.evaluation.lock'


def _evidence_files(output):
    if output != output.resolve() or not output.is_dir():
        raise ValueError(f'Invalid publication evidence root: {output}')
    present = set()
    pending = [output]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                path = Path(entry.path)
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    pending.append(path)
                elif not stat.S_ISREG(mode):
                    raise ValueError(f'Non-regular publication artifact: {path}')
                else:
                    relative = path.relative_to(output)
                    if not _excluded_evidence(relative):
                        present.add(relative.as_posix())
    return present


def _verify_evidence(output, files, known):
    if not isinstance(files, dict) or not {'progress.json', 'frozen-batch.json'} <= files.keys():
        raise ValueError('Approval evidence_sha256 must include progress.json and frozen-batch.json')
    for name, digest in files.items():
        path = Path(name)
        if (path.is_absolute() or path.as_posix() != name or path == Path('.') or '..' in path.parts
                or '\0' in name or _excluded_evidence(path)
                or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)):
            raise ValueError(f'Invalid approval evidence_sha256 entry: {name!r}')
    if _evidence_files(output) != files.keys():
        raise ValueError(f'Approval evidence file set changed: {output}')
    for name in sorted(files):
        path = output / name
        if path in known and hashlib.sha256(known[path]).hexdigest() != files[name]:
            raise ValueError(f'Approval evidence differs from receipt bytes: {path}')
        if path != path.resolve():
            raise ValueError(f'Linked publication evidence: {path}')
        with _regular_file(path) as stream:
            digest = hashlib.sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != files[name]:
            raise ValueError(f'Approval evidence content changed: {path}')
    if _evidence_files(output) != files.keys():
        raise ValueError(f'Approval evidence file set changed: {output}')


def _require_completed_progress(manifest, progress):
    expected = {(task['id'], parent) for task in manifest['tasks'] for parent in task['parent_ids']}
    actual = set()
    for task, entry in progress['tasks'].items():
        for row in entry['parents']:
            key = task, row['parent_id']
            planned = row.get('planned_slots')
            completed = row.get('completed_slots')
            if (key in actual or row['status'] != 'COMPLETED' or type(planned) is not int
                    or type(completed) is not int or planned <= 0 or completed != planned):
                raise ValueError(f'Approved progress has an incomplete or duplicate parent: {key}')
            actual.add(key)
    if not expected or actual != expected:
        raise ValueError('Approved progress does not cover every manifest parent')


def _verify_launch_acceptance(approval, artifacts, profile, guard, output):
    identity = profile['identity']
    extension = guard.get('extension_id')
    mode = guard.get('identity_policy')
    if (not isinstance(extension, str) or not extension or profile.get('extension_id') != extension
            or mode not in ('fresh', 'frozen-continuation') or identity.get('policy_mode') != mode
            or not isinstance(identity.get('manifest'), str)
            or (output.parent / identity['manifest']).resolve() != artifacts['manifest'][0]
            or artifacts['guard_state'][0] != artifacts['launch_profile'][0].with_name('launch-state.json')):
        raise ValueError('Approval launch_profile does not identify the approved manifest and guard')
    acceptance = _document(artifacts['launch_acceptance'][1])
    accepted_by = ('ORIGIN_PREAUTHORIZATION'
                   if mode == 'frozen-continuation'
                   and (profile.get('continuation') or {}).get('origin_preauthorized') is True else 'MAIN')
    for field, expected in {
        'schema': 'hardbench37-launcher-main-acceptance/v1',
        'extension_id': extension, 'identity_policy': mode, 'formal_output': str(output),
        'profile_sha256': approval['launch_profile_sha256'],
        'manifest_sha256': approval['manifest_sha256'], 'accepted_by': accepted_by,
    }.items():
        if acceptance.get(field) != expected:
            raise ValueError(f'Approval launch acceptance {field} does not match the approved launch')
    if (not isinstance(acceptance.get('manifest'), str)
            or not Path(acceptance['manifest']).is_absolute()
            or Path(acceptance['manifest']).resolve() != artifacts['manifest'][0]):
        raise ValueError('Approval launch acceptance manifest does not match the approved launch')
    if acceptance.get('accepted') is not True or {'dry_run', 'simulated'} & acceptance.keys():
        raise ValueError('Approval launch acceptance must be accepted and non-simulated')


def _approved_batch(output, progress_raw):
    """Validate new intake; pinned historical layers/resources do not use receipts."""
    approval_path = output / APPROVAL_NAME
    frozen_path = output / 'frozen-batch.json'
    if any(path.is_symlink() for path in (approval_path, frozen_path, output / 'progress.json')):
        raise ValueError('Approval, frozen batch, and progress must not be symlinks')
    approval_raw = _regular_bytes(approval_path)
    approval = _document(approval_raw)
    batch_id = approval.get('batch_id')
    if approval.get('schema') != APPROVAL_SCHEMA or not isinstance(batch_id, str) or not batch_id.strip():
        raise ValueError('Invalid orchestrator publication approval schema or batch_id')
    if _approved_path(approval, 'output') != output.resolve():
        raise ValueError('Approval output does not match the discovered batch')
    if 'evidence_sha256' not in approval:
        raise ValueError('New batch publication requires approval evidence_sha256')
    for field in ('launch_profile', 'launch_profile_sha256', 'launch_acceptance_sha256'):
        if field not in approval:
            raise ValueError(f'Approval evidence_sha256 requires {field}')
    manifest = _approved_path(approval, 'manifest')
    adjudication_path = _approved_path(approval, 'adjudication')
    config_path = _approved_path(approval, 'config_report')
    guard_path = _approved_path(approval, 'guard_state')
    profile = _approved_path(approval, 'launch_profile')
    acceptance = profile.with_name('main-acceptance.json')
    artifacts = {
        'manifest': (manifest, _regular_bytes(manifest)),
        'frozen_batch': (frozen_path, _regular_bytes(frozen_path)),
        'progress': (output / 'progress.json', progress_raw),
        'adjudication': (adjudication_path, _regular_bytes(adjudication_path)),
        'config_report': (config_path, _regular_bytes(config_path)),
        'guard_state': (guard_path, _regular_bytes(guard_path)),
        'launch_profile': (profile, _regular_bytes(profile)),
        'launch_acceptance': (acceptance, _regular_bytes(acceptance)),
    }
    for name, (_, raw) in artifacts.items():
        field = name + '_sha256'
        if approval.get(field) != hashlib.sha256(raw).hexdigest():
            raise ValueError(f'Approval {field} does not match the current artifact')
    if _document(artifacts['frozen_batch'][1]).get('manifest_sha256') != approval['manifest_sha256']:
        raise ValueError('Approved manifest does not match frozen-batch.json')
    adjudication = _document(artifacts['adjudication'][1])
    decision = adjudication.get('decision') or {}
    facts = adjudication.get('facts') or {}
    if (adjudication.get('schema') != ADJUDICATION_SCHEMA or adjudication.get('batch_id') != batch_id
            or adjudication.get('dry_run') is not False
            or decision.get('mode') != 'AUTO' or decision.get('verdict') != 'COMPLETE'
            or facts.get('run_output') != str(output.resolve())
            or facts.get('launch_mode') != 'REAL'
            or facts.get('launch_terminal') != 'COMPLETED_NO_RELAUNCH'
            or facts.get('all_parents_slots_completed') is not True
            or facts.get('config_verify') != 'PASS'):
        raise ValueError('Adjudication does not approve this completed real batch')
    config = _document(artifacts['config_report'][1])
    stats = config.get('stats') or {}
    if (stats.get('schema') != 'config-verifier-report/v1'
            or type(stats.get('warn_new')) is not int or stats['warn_new'] != 0
            or [row.get('workspace_root') for row in config.get('workspaces', [])] != [str(output)]):
        raise ValueError('Config report does not verify this batch with zero new warnings')
    guard = _document(artifacts['guard_state'][1])
    if (guard.get('schema') != 'hardbench37-launcher-guard-state/v1'
            or guard.get('status') != 'COMPLETED_NO_RELAUNCH'
            or {'dry_run', 'simulated'} & guard.keys()
            or guard.get('first_failure') is not None):
        raise ValueError('Launcher guard did not verify terminal completion')
    profile_doc = _document(artifacts['launch_profile'][1])
    if (profile_doc.get('schema') != 'hardbench37-launcher-profile/v1'
            or profile_doc.get('output_name') != output.name):
        raise ValueError('Approval launch profile does not match the launcher output')
    _require_completed_progress(_document(artifacts['manifest'][1]), _document(progress_raw))
    _verify_launch_acceptance(approval, artifacts, profile_doc, guard, output)
    files = approval['evidence_sha256']
    _verify_evidence(output, files, dict(artifacts.values()))
    # Re-read the small receipts after the potentially long evidence scan.
    for name, (path, raw) in artifacts.items():
        if path != path.resolve() or _regular_bytes(path) != raw:
            raise ValueError(f'Approval {name} changed during evidence verification: {path}')
    if _regular_bytes(approval_path) != approval_raw:
        raise ValueError(f'Publication approval changed during evidence verification: {output}')
    evidence = PublicationEvidence(manifest, approval['manifest_sha256'], dict(sorted(files.items())))
    return manifest, hashlib.sha256(approval_raw).hexdigest(), evidence


def discover_unknown_batches(cutoff=None):
    """Find and classify every output directory the layer plan does not know.

    Returns a dict with:
      eligible   ordered [(output, manifest)] of post-cutoff, FINISHED,
                 approved unknown batches, subject to continuation validation;
      legacy     report-only descriptors of rejected or historical unknowns;
      scanned    number of batch-shaped directories seen;
      known_count  plan-known directories among them.
    """
    cutoff = _timestamp(cutoff if cutoff is not None else NEW_BATCH_CUTOFF)
    if cutoff is None:
        raise ValueError('New batch cutoff must be a timezone-aware timestamp')
    eligible = []
    approvals, evidence = {}, {}
    legacy = []
    scanned = 0
    known = 0
    known_resolved = {path.resolve() for path in PLAN_KNOWN_OUTPUTS}
    roots = [(ROOT, 'root')]
    roots += [(Path(entry['root']), entry['name']) for entry in PLAN['extra_roots']]
    seen = set()
    for base, origin in roots:
        for directory in _walk_batch_dirs(base):
            resolved = directory.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            scanned += 1
            if resolved in known_resolved:
                known += 1
                continue
            descriptor = {
                'origin': origin,
                'output': output_label(directory),
                'manifest': None,
            }
            try:
                progress_raw = _regular_bytes(directory / 'progress.json')
                progress = _document(progress_raw)
                parents = [row for task in progress.get('tasks', {}).values()
                           for row in task.get('parents', [])]
                descriptor.update(
                    status=progress.get('status'),
                    finished_at=progress.get('finished_at'),
                    started_at=progress.get('started_at'),
                    parent_count=len(parents),
                    parent_status_counts=dict(Counter(row.get('status') for row in parents)))
            except INVALID_BATCH as error:
                descriptor.update(classification='invalid_progress', binding_error=str(error))
            else:
                timestamp = _timestamp(progress.get('finished_at'))
                if progress.get('status') != 'FINISHED':
                    descriptor['classification'] = 'not_finished'
                elif timestamp is None:
                    descriptor['classification'] = 'invalid_finished_at'
                elif timestamp <= cutoff:
                    descriptor['classification'] = 'pre_cutoff_superseded'
                else:
                    try:
                        manifest, approval_sha, binding = _approved_batch(directory, progress_raw)
                    except INVALID_BATCH as error:
                        descriptor.update(classification='publication_not_approved', binding_error=str(error))
                    else:
                        approvals[directory] = approval_sha
                        evidence[directory] = binding
                        eligible.append((directory, manifest, progress['finished_at'], timestamp))
                        continue
            legacy.append(descriptor)
    eligible.sort(key=lambda item: (item[3], str(item[0])))
    return {
        'eligible': [(output, manifest) for output, manifest, _, _ in eligible],
        'eligible_timestamps': {str(output): timestamp for output, _, timestamp, _ in eligible},
        'approvals': approvals,
        'evidence': evidence,
        'legacy': legacy,
        'scanned': scanned,
        'known_count': known,
    }


# ------------------------------------------------------- closure auto-loading


def discover_main_ruling():
    """Auto-load the terminal-adjudication closure appendix, if present."""
    candidates = sorted(path for path in ROOT.glob('*/main-ruling.json') if not path.is_symlink())
    if not candidates:
        return None
    if len(candidates) > 1:
        raise ValueError('Multiple main-ruling.json closure appendices found: '
                         + ', '.join(str(path) for path in candidates))
    path = candidates[0]
    ruling = read(path)
    if ruling.get('schema') != MAIN_RULING_SCHEMA:
        raise ValueError(f'Unexpected main-ruling schema: {path}')
    raw = path.read_bytes()
    appendix = {
        'path': str(path),
        'sha256': hashlib.sha256(raw).hexdigest(),
        'schema': ruling.get('schema'),
        'ruled_at_local': ruling.get('ruled_at_local'),
        'ruled_by': ruling.get('ruled_by'),
        'terminal_state': ruling.get('terminal_state'),
        'rulings': ruling.get('rulings'),
        'accounting_after_ruling': ruling.get('accounting_after_ruling'),
        'terms': ruling.get('terms'),
        'supplementary_appendix': ruling.get('supplementary_appendix'),
    }
    reference = ruling.get('candidates_reference') or {}
    candidates_path = path.parent / reference.get('path', 'candidates.json')
    if candidates_path.is_file():
        digest = hashlib.sha256(candidates_path.read_bytes()).hexdigest()
        appendix['candidates_reference'] = {
            'path': str(candidates_path),
            'sha256': digest,
            'sha256_matches': reference.get('sha256') == digest,
        }
        if reference.get('sha256') != digest:
            raise ValueError(f'main-ruling candidates.json hash mismatch: {candidates_path}')
    evidence_checks = {}
    for parent, entry in (ruling.get('supplementary_appendix') or {}).items():
        missing = [item for item in entry.get('evidence', [])
                   if not (Path(item) if Path(item).is_absolute() else ROOT / item).exists()]
        if missing:
            evidence_checks[parent] = {'missing_evidence': missing}
    appendix['supplementary_evidence_checks'] = evidence_checks
    appendix['supplementary_appendix_parent_count'] = len(ruling.get('supplementary_appendix') or {})
    return appendix


def store_goal_progress_snapshot(raw):
    history = ROOT / GOAL_PROGRESS_HISTORY
    history.mkdir(exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()
    path = history / f'{digest}.json'
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError(f'Goal progress snapshot content mismatch: {path}')
    else:
        _atomic_write(path, raw)
    return path, digest


def _atomic_write(target, raw, *, before_replace=None):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix='.goal-progress-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        result = before_replace() if before_replace is not None else None
        os.replace(temporary, target)
        return result
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_goal_progress(report, target, *, official=False, before_replace=None):
    raw = (json.dumps(report, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if not official:
        _atomic_write(target, raw, before_replace=before_replace)
        return {}

    def applied_batches(document):
        # Frozen v1 reports predate discovery; the pinned v2 baseline has an empty list.
        if 'audit_engine' not in document:
            return set()
        return {(item['output'], item['manifest']) for item in document['audit_engine']['applied_new_batches']}

    def finalize():
        try:
            previous = _regular_bytes(target)
        except FileNotFoundError:
            previous = None
        if previous is not None:
            dropped = applied_batches(_document(previous)) - applied_batches(report)
            if dropped:
                output, manifest = min(dropped)
                raise ValueError(f'Previously published batch no longer admitted: {output} ({manifest})')
        if before_replace is not None:
            before_replace()
        # The candidate is staged, but neither snapshot is written until all checks pass.
        if previous is not None:
            store_goal_progress_snapshot(previous)
        return store_goal_progress_snapshot(raw)

    snapshot, digest = _atomic_write(target, raw, before_replace=finalize)
    return {'new_immutable_snapshot_path': str(snapshot), 'new_immutable_snapshot_sha256': digest}


def manifest_for(output):
    """Resolve an output's manifest (sha/sibling first, legacy name rules kept)."""
    return resolve_manifest(output)


def output_label(output):
    return output.name if output.parent == ROOT else str(output)


def collect(output, manifest_path=None):
    manifest = read(manifest_path or manifest_for(output))
    progress = read(output / 'progress.json')
    judge = manifest['policy']['harness'].split('+', 1)[-1]
    tasks = manifest.get('tasks')
    if tasks is None:
        tasks = [{'id': manifest['task_id'], 'specification': manifest['specification']['path']}]
    rows = {}
    for task in tasks:
        for row in progress['tasks'][task['id']]['parents']:
            key = task['id'], row['parent_id']
            if key in rows:
                raise ValueError(f'Duplicate parent record in {output}: {key}')
            rows[key] = {**row, 'task': task['id'], 'judge': judge,
                         'source': task.get('source'), 'checkpoint': task.get('checkpoint'),
                         'specification': task['specification'], 'output': str(output)}
    return rows, progress


def collect_group(mappings, statuses):
    combined = {}
    sources = {}
    for output, manifest_path in mappings.items():
        if not (output / 'progress.json').is_file():
            continue
        rows, statuses[output_label(output)] = collect(output, manifest_path)
        overlap = set(combined) & set(rows)
        if overlap:
            details = ', '.join(f'{task}/{parent}: {sources[task, parent]} vs {output}'
                                for task, parent in sorted(overlap))
            raise ValueError(f'Parent overlap within one output group; refusing to choose silently: {details}')
        combined.update(rows)
        sources.update({key: output for key in rows})
    return combined


def collect_latest_history(mappings, statuses):
    combined = {}
    superseded = []
    for output, manifest_path in mappings.items():
        if not (output / 'progress.json').is_file():
            continue
        rows, statuses[output_label(output)] = collect(output, manifest_path)
        for key in sorted(set(combined) & set(rows)):
            older = combined[key]
            newer = rows[key]
            superseded.append({
                'task': key[0], 'parent': key[1],
                'older_output': older['output'], 'older_status': older['status'],
                'latest_output': newer['output'], 'latest_status': newer['status'],
            })
        combined.update(rows)
    return combined, superseded


def collect_t095(statuses):
    selected = {}
    for name, mappings, allowed_parents in T095_PRIORITY_OUTPUTS:
        rows = collect_group(mappings, statuses)
        unexpected = set(rows) - allowed_parents
        if unexpected:
            details = ', '.join(f'{task}/{parent}' for task, parent in sorted(unexpected))
            raise ValueError(f'{name} published parents outside its explicit priority scope: {details}')
        require_complete_double_judgment(rows, name)
        selected.update(rows)
    return selected


def require_disjoint(left, right, left_name, right_name):
    overlap = set(left) & set(right)
    if overlap:
        details = ', '.join(f'{task}/{parent}' for task, parent in sorted(overlap))
        raise ValueError(f'{left_name} and {right_name} parent overlap; refusing to choose silently: {details}')


def valid_vote_count(key, row):
    task, parent = key
    selected = row.get('selected_attempt', '.')
    work = Path(row['output']) / task / parent / selected
    return sum(1 for path in _evidence_glob(work / 'slots', '*.json')
               if read(path).get('judgment_completed') is True)


def require_zero_vote_takeover(older, newer, older_name, newer_name):
    for key in set(older) & set(newer):
        row = older[key]
        task, parent = key
        valid_votes = valid_vote_count(key, row)
        if row['status'] == 'COMPLETED' or valid_votes:
            raise ValueError(
                f'{older_name} -> {newer_name} unsafe takeover for {task}/{parent}: '
                f'status={row["status"]}, valid_votes={valid_votes}')


def preserve_completed_takeovers(older, newer, older_name, newer_name, preserved_completed):
    for key in sorted(set(older) & set(newer)):
        old, new = older[key], newer[key]
        if old['judge'] != new['judge']:
            raise ValueError(f'{older_name} -> {newer_name} would mix judges for {key}')
        if old['status'] == 'COMPLETED' and new['status'] != 'COMPLETED':
            preserved_completed.append({
                'task': key[0], 'parent': key[1],
                'preserved_output': old['output'], 'pending_output': new['output'],
                'pending_status': new['status'], 'older_source': older_name, 'newer_source': newer_name,
            })
            del newer[key]
    require_zero_vote_takeover(older, newer, older_name, newer_name)


def require_complete_double_judgment(rows, description):
    for key, row in sorted(rows.items()):
        if row['status'] != 'COMPLETED':
            continue
        votes = valid_vote_count(key, row)
        if not votes or row.get('planned_slots') != votes or row.get('completed_slots') != votes:
            raise ValueError(f'{description} COMPLETED parent lacks its full valid vote set: {key}')
        work = Path(row['output']) / key[0] / key[1] / row.get('selected_attempt', '.')
        frozen_path = Path(row['output']) / 'frozen-batch.json'
        native_required = (_evidence_exists(frozen_path)
                           and read(frozen_path).get('evaluator_code_sha256') is not None)
        conditions, checked = set(), set()
        for path in _evidence_glob(work / 'slots', '*.json'):
            slot = read(path)
            if slot.get('judgment_completed') is not True:
                continue
            if not isinstance(slot.get('verdict'), str) or slot['verdict'] not in {'PASS', 'FAIL', 'UNKNOWN'}:
                raise ValueError(f'{description} COMPLETED parent has an invalid verdict: {key}')
            if not slot.get('process') and not native_required:
                continue
            process_path = _resolve_evidence(work / slot.get('process', ''))
            if process_path.parent != work.resolve():
                raise ValueError(f'{description} selected judge process escapes its parent: {key}')
            process = read(process_path)
            if native_required or process.get('schema') == 'judge-invocation/v1':
                invocation = _resolve_evidence(work / process['invocation'])
                if invocation.parent != work.resolve() / 'invocations':
                    raise ValueError(f'{description} selected judge invocation escapes its parent: {key}')
                if invocation not in checked:
                    conditions.add(validate_continuation_condition(invocation, process, {}))
                    checked.add(invocation)
            elif any(field in process for field in (
                    'request_parameters', 'temperature', 'api_protocol', 'endpoint_sha256')):
                raise ValueError(f'{description} call condition lacks original native evidence: {key}')
        if len(conditions) > 1:
            raise ValueError(f'{description} mixes actual judge call conditions/generation: {key}')
        judgment = pair_metrics({key: row})
        if judgment['issues'] or judgment['pairs'] * 2 != votes:
            raise ValueError(f'{description} COMPLETED parent lacks complete double judgments: {key}')


def validate_t097_v27_lineage(step_rows, minimax_v12, newer):
    key = 'T097', 'C10#1'
    if set(newer) != {key} or key not in step_rows or key not in minimax_v12:
        raise ValueError('T097 v27 lineage must contain exactly T097/C10#1 with Step v8 and MiniMax v12 history')
    step, older, new = step_rows[key], minimax_v12[key], newer[key]
    if older['judge'] != 'MiniMax-M3.1-Flash' or new['judge'] != older['judge']:
        raise ValueError('T097 v27 lineage would mix non-MiniMax judgments')
    step_votes = valid_vote_count(key, step)
    older_votes = valid_vote_count(key, older)
    new_votes = valid_vote_count(key, new)
    if new_votes < step_votes or new_votes < older_votes:
        raise ValueError(
            f'T097 v27 lineage loses valid votes: selected={new_votes}, '
            f'Step={step_votes}, MiniMax_v12={older_votes}')
    if step['status'] == 'COMPLETED' and new['status'] != 'COMPLETED':
        raise ValueError('T097 v27 non-completed lineage cannot overwrite Step COMPLETED')
    if new['status'] == 'COMPLETED':
        require_complete_double_judgment({key: new}, 'T097 v27 lineage')

    manifest_path = next(iter(MINIMAX_T097_V27_LINEAGE_OUTPUTS.values()))
    recovery = read(manifest_path).get('v27_recovery', {})
    if Path(recovery.get('reuse_from', '')) != Path(older['output']):
        raise ValueError('T097 v27 lineage does not reuse the selected MiniMax v12 parent')
    expected_fields = {
        'source_status': older['status'],
        'source_selected_attempt': older.get('selected_attempt'),
        'source_planned_slots': older.get('planned_slots'),
        'source_completed_slots': older_votes,
        'valid_votes_in_scope': older_votes,
        'judge_model': new['judge'],
        'full_parent_double_judgment': True,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T097 v27 lineage manifest mismatch for {field}: {recovery.get(field)!r}')
    if recovery.get('other_judge_models_allowed') is not False \
            or recovery.get('migrate_step_judgments') is not False:
        raise ValueError('T097 v27 lineage does not exclude Step or other judge votes')

    selected = older.get('selected_attempt', '.')
    older_work = Path(older['output']) / key[0] / key[1] / selected
    new_selected = new.get('selected_attempt', '.')
    new_work = Path(new['output']) / key[0] / key[1] / new_selected
    retained = sorted(
        path.name for path in (older_work / 'slots').glob('*.json')
        if read(path).get('judgment_completed') is True)
    parent_label = f'{key[0]}/{key[1]}'
    if sorted(recovery.get('retained_completed_slots', {}).get(parent_label, [])) != retained:
        raise ValueError('T097 v27 retained-slot manifest does not match all valid MiniMax v12 votes')
    for name in retained:
        if (older_work / 'slots' / name).read_bytes() != (new_work / 'slots' / name).read_bytes():
            raise ValueError(f'T097 v27 changed a retained MiniMax v12 vote: {name}')
    return {
        'parent': parent_label,
        'step_output': step['output'], 'step_status': step['status'], 'step_valid_votes': step_votes,
        'minimax_v12_output': older['output'], 'minimax_v12_valid_votes': older_votes,
        'selected_output': new['output'], 'selected_status': new['status'],
        'selected_valid_votes': new_votes, 'selected_completed_slots': new.get('completed_slots'),
        'selected_planned_slots': new.get('planned_slots'),
        'retained_minimax_v12_vote_count': len(retained),
        'whole_parent_replacement': True, 'step_votes_reused': False,
    }


def apply_failed_v27_priority(minimax_v21, minimax_v27, scope, current, preserved_completed):
    if len(scope) != 90 or set(minimax_v27) != scope:
        raise ValueError(f'MiniMax failed v27 must publish exactly its 90-parent scope: {len(minimax_v27)}')
    for key, new in minimax_v27.items():
        if new['judge'] != 'MiniMax-M3.1-Flash':
            raise ValueError(f'MiniMax failed v27 would mix judges for {key}: {new["judge"]}')
        if key in minimax_v21:
            old = minimax_v21[key]
            if old['judge'] != new['judge']:
                raise ValueError(f'MiniMax v21 -> failed v27 would mix judges for {key}')
            for field in ('source', 'specification', 'checkpoint'):
                if old.get(field) != new.get(field):
                    raise ValueError(f'MiniMax v21 -> failed v27 {field} mismatch for {key}')
    require_complete_double_judgment(minimax_v27, 'MiniMax failed v27')
    completed_sources = {
        f'{task}/{parent}': row['output']
        for (task, parent), row in sorted(minimax_v27.items()) if row['status'] == 'COMPLETED'}
    not_republished = sorted(set(minimax_v21) - set(minimax_v27))
    for key in sorted(set(minimax_v21) & set(minimax_v27)):
        old, new = minimax_v21[key], minimax_v27[key]
        if old['status'] == 'COMPLETED' and new['status'] != 'COMPLETED':
            preserved_completed.append({
                'task': key[0], 'parent': key[1],
                'preserved_output': old['output'], 'pending_output': new['output'],
                'pending_status': new['status'],
                'older_source': 'MiniMax fresh v21 priority',
                'newer_source': 'MiniMax failed v27 priority',
            })
            del minimax_v27[key]
    current.update(minimax_v27)
    return {
        'scope_count': len(scope),
        'published_parent_count': len(scope),
        'effective_replacement_count': len(minimax_v27),
        'completed_replacement_count': len(completed_sources),
        'completed_sources': completed_sources,
        'v21_completed_not_republished_and_preserved': [
            f'{task}/{parent}' for task, parent in not_republished
            if minimax_v21[task, parent]['status'] == 'COMPLETED'],
        'whole_parent_replacement': True,
    }


def minimax_v28_manifest_scope(manifest_path, rows, target, expected_count):
    scope = fresh_manifest_scope(manifest_path, rows, target)
    recovery = read(manifest_path).get('v28_recovery', {})
    if len(scope) != expected_count or recovery.get('included_parents') != expected_count:
        raise ValueError(f'MiniMax v28 scope differs from {expected_count}: {manifest_path}')
    expected_fields = {
        'kind': 'infrastructure_only',
        'reuse_from': str(next(iter(MINIMAX_FAILED_V27_PRIORITY_OUTPUTS))),
        'source_manifest': str(next(iter(MINIMAX_FAILED_V27_PRIORITY_OUTPUTS.values()))),
        'judge_model': 'MiniMax-M3.1-Flash',
        'other_judge_models_allowed': False,
        'full_parent_double_judgment': True,
        'migrate_step_judgments': False,
        'retry_mode': 'infrastructure_only',
        'step_in_flight_parent_overlap': False,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'MiniMax v28 manifest mismatch for {field}: {recovery.get(field)!r}')
    return scope


def minimax_v30_manifest_scope(manifest_path, rows, target):
    scope = fresh_manifest_scope(manifest_path, rows, target)
    recovery = read(manifest_path).get('v30_recovery', {})
    if len(scope) != 37 or recovery.get('included_parents') != 37:
        raise ValueError(f'MiniMax v30-b scope differs from 37: {manifest_path}')
    expected_fields = {
        'kind': 'infrastructure_only',
        'reuse_from': str(next(iter(MINIMAX_FAILED_V27_PRIORITY_OUTPUTS))),
        'source_manifest': str(next(iter(MINIMAX_FAILED_V27_PRIORITY_OUTPUTS.values()))),
        'judge_model': 'MiniMax-M3.1-Flash',
        'other_judge_models_allowed': False,
        'full_parent_double_judgment': True,
        'migrate_step_judgments': False,
        'retry_mode': 'infrastructure_only',
        'step_in_flight_parent_overlap': False,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'MiniMax v30-b manifest mismatch for {field}: {recovery.get(field)!r}')
    return scope


def apply_minimax_running_priority(rows, scope, current, preserved_completed,
                                   older_source, newer_source):
    published = set(rows)
    if not published <= scope:
        raise ValueError(f'{newer_source} published parents outside its declared scope')
    require_complete_double_judgment(rows, newer_source)
    completed_sources = {
        f'{task}/{parent}': row['output']
        for (task, parent), row in sorted(rows.items()) if row['status'] == 'COMPLETED'}
    preserved = []
    for key in sorted(rows):
        if key not in current:
            raise ValueError(f'{newer_source} has no previous current parent: {key}')
        old, new = current[key], rows[key]
        if old['judge'] != new['judge'] or new['judge'] != 'MiniMax-M3.1-Flash':
            raise ValueError(f'{older_source} -> {newer_source} would mix judges for {key}')
        for field in ('source', 'specification', 'checkpoint'):
            if old.get(field) != new.get(field):
                raise ValueError(f'{older_source} -> {newer_source} {field} mismatch for {key}')
        if old['status'] == 'COMPLETED' and new['status'] != 'COMPLETED':
            label = f'{key[0]}/{key[1]}'
            preserved.append(label)
            preserved_completed.append({
                'task': key[0], 'parent': key[1],
                'preserved_output': old['output'], 'pending_output': new['output'],
                'pending_status': new['status'],
                'older_source': older_source, 'newer_source': newer_source,
            })
            del rows[key]
    current.update(rows)
    return {
        'scope_count': len(scope),
        'published_parent_count': len(published),
        'deferred_in_flight_scope': [
            f'{task}/{parent}' for task, parent in sorted(scope - published)],
        'effective_replacement_count': len(rows),
        'completed_replacement_count': len(completed_sources),
        'completed_sources': completed_sources,
        'preserved_completed_parents': preserved,
        'preserved_completed_count': len(preserved),
        'effective_sources': {
            f'{task}/{parent}': {'output': row['output'], 'status': row['status']}
            for (task, parent), row in sorted(rows.items())},
        'whole_parent_replacement': True,
    }


def validate_minimax_v33_lineage(source_rows, newer):
    specifications = {
        ('T009', 'H03'): (9, 10, 'FAIL'),
        ('T027', 'C7#12'): (3, 4, 'PASS'),
        ('T023', 'H08'): (0, 0, None),
    }
    if set(newer) != set(specifications):
        raise ValueError('MiniMax targeted v33 must publish exactly T009/H03, T027/C7#12 and T023/H08')
    manifests = {str(output): path for output, path in MINIMAX_TARGETED_V33_PRIORITY_OUTPUTS.items()}
    audits = {}
    for key, (retained_count, total_count, added_verdict) in specifications.items():
        old, new = source_rows[key], newer[key]
        if not old['output'].endswith('output-minimax-infrastructure-v28-a'):
            raise ValueError(f'MiniMax v33 source is not v28A for {key}')
        if old['judge'] != 'MiniMax-M3.1-Flash' or new['judge'] != old['judge']:
            raise ValueError(f'MiniMax v33 would mix judges for {key}')
        old_votes = valid_vote_count(key, old)
        new_votes = valid_vote_count(key, new)
        expected_status = 'NEEDS_RETRY' if total_count == 0 else 'COMPLETED'
        if old_votes != retained_count or new_votes != total_count or new['status'] != expected_status:
            raise ValueError(
                f'MiniMax v33 vote/status mismatch for {key}: '
                f'old={old_votes}, new={new_votes}, status={new["status"]}')
        recovery = read(manifests[new['output']]).get('v33_recovery', {})
        expected_fields = {
            'reuse_from': old['output'], 'new_output': new['output'],
            'source_selected_attempt': old.get('selected_attempt', '.'),
            'source_planned_slots': new.get('planned_slots'),
            'source_completed_slots': old_votes,
            'judge_model': new['judge'], 'other_judge_models_allowed': False,
            'full_parent_double_judgment': True,
            'valid_vote_parents_in_scope': int(bool(old_votes)),
            'valid_votes_in_scope': old_votes,
            'expected_retained_slots': retained_count,
            'expected_retry_slots': total_count - retained_count if total_count else 2,
            'migrate_step_judgments': False, 'included_parents': 1,
        }
        for field, expected in expected_fields.items():
            if recovery.get(field) != expected:
                raise ValueError(f'MiniMax v33 manifest mismatch for {key}/{field}: {recovery.get(field)!r}')
        old_work = Path(old['output']) / key[0] / key[1] / old.get('selected_attempt', '.')
        new_work = Path(new['output']) / key[0] / key[1] / new.get('selected_attempt', '.')
        old_valid = {
            path.name: read(path) for path in (old_work / 'slots').glob('*.json')
            if read(path).get('judgment_completed') is True}
        new_valid = {
            path.name: read(path) for path in (new_work / 'slots').glob('*.json')
            if read(path).get('judgment_completed') is True}
        retained = sorted(old_valid)
        label = f'{key[0]}/{key[1]}'
        if sorted(recovery.get('retained_completed_slots', {}).get(label, [])) != retained:
            raise ValueError(f'MiniMax v33 retained slots differ from v28A for {key}')
        for name in retained:
            if (old_work / 'slots' / name).read_bytes() != (new_work / 'slots' / name).read_bytes():
                raise ValueError(f'MiniMax v33 changed retained vote {key}/{name}')
        added = sorted(set(new_valid) - set(retained))
        if added_verdict is None:
            if added:
                raise ValueError(f'MiniMax v33 zero-vote parent gained votes: {key}/{added}')
            verdict = None
        else:
            if len(added) != 1 or new_valid[added[0]].get('verdict') != added_verdict:
                raise ValueError(f'MiniMax v33 added verdict mismatch for {key}: {added}')
            verdict = new_valid[added[0]]['verdict']
        audits[label] = {
            'source_output': old['output'], 'selected_output': new['output'],
            'source_valid_votes': old_votes, 'retained_vote_count': len(retained),
            'selected_status': new['status'], 'selected_valid_votes': new_votes,
            'selected_planned_slots': new.get('planned_slots'),
            'added_slots': added, 'added_verdict': verdict, 'step_votes_reused': False,
        }
    return audits


def validate_minimax_v34_lineage(source_rows, current, newer):
    specifications = {
        ('T020', 'H02'): (4, 10, 6, 'COMPLETED'),
        ('T018', 'C6#15'): (2, 2, 0, 'NEEDS_RETRY'),
    }
    if not set(specifications) <= set(newer):
        raise ValueError('MiniMax v34 requires the T020/v34b and T018/v34b parent rows')
    manifests = {str(output): path for output, path in MINIMAX_TARGETED_V34_PRIORITY_OUTPUTS.items()}
    audits = {}
    for key, (retained_count, total_count, added_count, expected_status) in specifications.items():
        old, new = source_rows[key], newer[key]
        if not old['output'].endswith('output-minimax-infrastructure-v30-b'):
            raise ValueError(f'MiniMax v34 source is not v30B for {key}')
        if old['judge'] != 'MiniMax-M3.1-Flash' or new['judge'] != old['judge']:
            raise ValueError(f'MiniMax v34 would mix judges for {key}')
        old_votes = valid_vote_count(key, old)
        new_votes = valid_vote_count(key, new)
        if old_votes != retained_count or new_votes != total_count or new['status'] != expected_status:
            raise ValueError(f'MiniMax v34 vote/status mismatch for {key}')
        recovery = read(manifests[new['output']]).get('v34_recovery', {})
        expected_fields = {
            'reuse_from': old['output'],
            'new_output': new['output'].replace('v34b', 'v34'),
            'source_selected_attempt': old.get('selected_attempt', '.'),
            'source_planned_slots': new.get('planned_slots'),
            'source_completed_slots': old_votes,
            'judge_model': new['judge'], 'other_judge_models_allowed': False,
            'full_parent_double_judgment': True,
            'valid_vote_parents_in_scope': 1, 'valid_votes_in_scope': old_votes,
            'expected_retained_slots': retained_count,
            'expected_retry_slots': 6 if key == ('T020', 'H02') else 2,
            'migrate_step_judgments': False, 'included_parents': 1,
        }
        for field, expected in expected_fields.items():
            if recovery.get(field) != expected:
                raise ValueError(f'MiniMax v34 manifest mismatch for {key}/{field}: {recovery.get(field)!r}')
        old_work = Path(old['output']) / key[0] / key[1] / old.get('selected_attempt', '.')
        new_work = Path(new['output']) / key[0] / key[1] / new.get('selected_attempt', '.')
        old_valid = {
            path.name for path in (old_work / 'slots').glob('*.json')
            if read(path).get('judgment_completed') is True}
        new_valid = {
            path.name for path in (new_work / 'slots').glob('*.json')
            if read(path).get('judgment_completed') is True}
        label = f'{key[0]}/{key[1]}'
        if sorted(recovery.get('retained_completed_slots', {}).get(label, [])) != sorted(old_valid):
            raise ValueError(f'MiniMax v34 retained slots differ from v30B for {key}')
        for name in old_valid:
            if (old_work / 'slots' / name).read_bytes() != (new_work / 'slots' / name).read_bytes():
                raise ValueError(f'MiniMax v34 changed retained vote {key}/{name}')
        added = sorted(new_valid - old_valid)
        if len(added) != added_count:
            raise ValueError(f'MiniMax v34 new-vote count mismatch for {key}: {added}')
        audits[label] = {
            'source_output': old['output'], 'selected_output': new['output'],
            'source_valid_votes': old_votes, 'retained_vote_count': len(old_valid),
            'selected_status': new['status'], 'selected_valid_votes': new_votes,
            'selected_planned_slots': new.get('planned_slots'),
            'added_slot_count': len(added), 'added_slots': added, 'step_votes_reused': False,
        }

    key = 'T023', 'H08'
    old = current[key]
    if old['status'] != 'NEEDS_RETRY' or valid_vote_count(key, old):
        raise ValueError('T023 v34 must start from the old zero-vote NEEDS_RETRY parent')
    output = ROOT / 'output-minimax-t023-h08-prebuilt-v34'
    recovery = read(MINIMAX_TARGETED_V34_PRIORITY_OUTPUTS[output]).get('v34_recovery', {})
    expected_fields = {
        'source_output': old['output'], 'fresh_output': str(output),
        'judge_model': 'MiniMax-M3.1-Flash', 'other_judge_models_allowed': False,
        'fresh_review': True, 'fresh_capture': True,
        'review_reuse': False, 'capture_reuse': False,
        'full_parent_double_judgment': True, 'expected_double_judgment_slots': 2,
        'valid_vote_parents_in_scope': 0, 'valid_votes_in_scope': 0,
        'new_parent_has_old_votes': False,
        'migrate_step_judgments': False, 'migrate_minimax_judgments': False,
        'reuse_from': None, 'reuse_acquisition': False, 'included_parents': 1,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T023 v34 prebuilt manifest mismatch for {field}: {recovery.get(field)!r}')
    prebuilt = Path(recovery.get('prebuilt_candidates', ''))
    if not prebuilt.is_file():
        raise ValueError('T023 v34 prebuilt candidate registry is missing')
    return {
        'lineage': audits,
        't023_prebuilt': {
            'source_output': old['output'], 'fresh_output': str(output),
            'published_status': newer.get(key, {}).get('status', 'NOT_PUBLISHED'),
            'fresh_review': True, 'fresh_capture': True, 'expected_double_judgment_slots': 2,
        },
    }


def validate_minimax_v35_lineage(current, step_history, newer):
    key = 'T115', 'H01'
    old_minimax, old_step = current[key], step_history[key]
    if old_minimax['status'] == 'COMPLETED' or valid_vote_count(key, old_minimax):
        raise ValueError('T115 v35 requires zero-vote old MiniMax history')
    if old_step['status'] == 'COMPLETED' or valid_vote_count(key, old_step):
        raise ValueError('T115 v35 requires zero-vote latest Step history')
    output = ROOT / 'output-minimax-t115-h01-judge-v35'
    recovery = read(MINIMAX_TARGETED_V35_PRIORITY_OUTPUTS[output]).get('v35_recovery', {})
    source_output = ROOT / 'output-step-t115-h01-prebuilt-v30'
    source_progress = read(source_output / 'progress.json')
    source_row = next(row for row in source_progress['tasks']['T115']['parents'] if row['parent_id'] == 'H01')
    source_row['output'] = str(source_output)
    if source_row['status'] == 'COMPLETED' or valid_vote_count(key, source_row):
        raise ValueError('T115 v35 manifest Step v30 source contains valid votes')
    expected_fields = {
        'source_output': str(source_output), 'source_selected_attempt': '.',
        'source_planned_slots': 2, 'source_completed_slots': 0,
        'judge_model': 'MiniMax-M3.1-Flash', 'other_judge_models_allowed': False,
        'fresh_review': True, 'fresh_capture': True, 'fresh_judgment': True,
        'review_reuse': False, 'capture_reuse': False,
        'reuse_acquisition': False, 'reuse_from': None,
        'full_parent_double_judgment': True, 'expected_double_judgment_slots': 2,
        'valid_vote_parents_in_scope': 0, 'valid_votes_in_scope': 0,
        'new_parent_has_old_votes': False, 'no_vote_mixing': True,
        'migrate_step_judgments': False, 'migrate_minimax_judgments': False,
        'direct_reuse_allowed': False, 'build_identity_fabricated': False,
        'included_parents': 1, 'new_output': str(output),
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T115 v35 manifest mismatch for {field}: {recovery.get(field)!r}')
    if not Path(recovery.get('prebuilt_candidates', '')).is_file():
        raise ValueError('T115 v35 prebuilt candidate registry is missing')
    if key in newer and newer[key]['judge'] != 'MiniMax-M3.1-Flash':
        raise ValueError('T115 v35 would mix non-MiniMax judgments')
    t115_audit = {
        'old_minimax_output': old_minimax['output'], 'old_minimax_status': old_minimax['status'],
        'old_step_output': old_step['output'], 'old_step_status': old_step['status'],
        'source_step_v30_output': str(source_output), 'source_step_v30_status': source_row['status'],
        'old_valid_votes': 0, 'fresh_review': True, 'fresh_capture': True,
        'fresh_judgment': True, 'step_votes_reused': False,
        'published_status': newer.get(key, {}).get('status', 'NOT_PUBLISHED'),
        'selected_output': str(output),
    }

    key = 'T018', 'C6#15'
    old = current[key]
    if old['status'] == 'COMPLETED' or valid_vote_count(key, old) != 2:
        raise ValueError('T018 v35 requires the v34b two-vote non-completed parent')
    output = ROOT / 'output-minimax-t018-c6-15-retry-v35'
    recovery = read(MINIMAX_TARGETED_V35_PRIORITY_OUTPUTS[output]).get('v35_recovery', {})
    expected_fields = {
        'reuse_from': old['output'], 'new_output': str(output),
        'source_selected_attempt': old.get('selected_attempt', '.'),
        'source_planned_slots': 4, 'source_completed_slots': 2,
        'judge_model': 'MiniMax-M3.1-Flash', 'other_judge_models_allowed': False,
        'full_parent_double_judgment': True,
        'valid_vote_parents_in_scope': 1, 'valid_votes_in_scope': 2,
        'expected_retained_slots': 2, 'expected_retry_slots': 2, 'expected_final_slots': 4,
        'migrate_step_judgments': False, 'included_parents': 1,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T018 v35 manifest mismatch for {field}: {recovery.get(field)!r}')
    old_work = Path(old['output']) / key[0] / key[1] / old.get('selected_attempt', '.')
    old_valid = {
        path.name for path in (old_work / 'slots').glob('*.json')
        if read(path).get('judgment_completed') is True}
    label = f'{key[0]}/{key[1]}'
    if sorted(recovery.get('retained_completed_slots', {}).get(label, [])) != sorted(old_valid):
        raise ValueError('T018 v35 retained slots differ from v34b')
    added = []
    if key in newer:
        new = newer[key]
        new_votes = valid_vote_count(key, new)
        if new['judge'] != old['judge'] or not 2 <= new_votes <= 4 or new.get('planned_slots') != 4:
            raise ValueError('T018 v35 vote or judge mismatch')
        new_work = Path(new['output']) / key[0] / key[1] / new.get('selected_attempt', '.')
        new_valid = {
            path.name for path in (new_work / 'slots').glob('*.json')
            if read(path).get('judgment_completed') is True}
        for name in old_valid:
            if (old_work / 'slots' / name).read_bytes() != (new_work / 'slots' / name).read_bytes():
                raise ValueError(f'T018 v35 changed retained vote: {name}')
        added = sorted(new_valid - old_valid)
        if any(name not in {'0002-r1.json', '0002-r2.json'} for name in added):
            raise ValueError(f'T018 v35 added votes outside the declared retry slots: {added}')
    t018_audit = {
        'source_output': old['output'], 'selected_output': str(output),
        'retained_vote_count': len(old_valid), 'retry_slots': ['0002-r1.json', '0002-r2.json'],
        'published_status': newer.get(key, {}).get('status', 'NOT_PUBLISHED'),
        'selected_valid_votes': valid_vote_count(key, newer[key]) if key in newer else 0,
        'selected_planned_slots': 4, 'added_slots': added, 'step_votes_reused': False,
    }
    return {'t115_judge_takeover': t115_audit, 't018_lineage': t018_audit}


def validate_minimax_v36_lineage(current, newer):
    key = 'T018', 'C6#15'
    if set(newer) != {key}:
        raise ValueError('MiniMax v36 must publish exactly T018/C6#15')
    old, new = current[key], newer[key]
    if not old['output'].endswith('output-minimax-t018-c6-15-retry-v35'):
        raise ValueError('T018 v36 source is not the selected v35 parent')
    if old['status'] == 'COMPLETED' or valid_vote_count(key, old) != 2:
        raise ValueError('T018 v36 requires the two-vote non-completed v35 parent')
    if new['judge'] != old['judge'] or new['judge'] != 'MiniMax-M3.1-Flash':
        raise ValueError('T018 v36 would mix judges')
    if new['status'] != 'COMPLETED' or valid_vote_count(key, new) != 4 or new.get('planned_slots') != 4:
        raise ValueError('T018 v36 must be COMPLETED with four valid votes')
    recovery = read(MINIMAX_TARGETED_V36_PRIORITY_OUTPUTS[Path(new['output'])]).get('v36_recovery', {})
    expected_fields = {
        'reuse_from': old['output'], 'new_output': new['output'],
        'source_selected_attempt': old.get('selected_attempt', '.'),
        'source_planned_slots': 4, 'source_completed_slots': 2,
        'judge_model': new['judge'], 'other_judge_models_allowed': False,
        'full_parent_double_judgment': True,
        'valid_vote_parents_in_scope': 1, 'valid_votes_in_scope': 2,
        'expected_retained_slots': 2, 'expected_retry_slots': 2, 'expected_final_slots': 4,
        'migrate_step_judgments': False, 'included_parents': 1,
        'historical_tickets_modified': False,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T018 v36 manifest mismatch for {field}: {recovery.get(field)!r}')
    old_work = Path(old['output']) / key[0] / key[1] / old.get('selected_attempt', '.')
    new_work = Path(new['output']) / key[0] / key[1] / new.get('selected_attempt', '.')
    old_valid = {
        path.name for path in (old_work / 'slots').glob('*.json')
        if read(path).get('judgment_completed') is True}
    new_valid = {
        path.name: read(path) for path in (new_work / 'slots').glob('*.json')
        if read(path).get('judgment_completed') is True}
    label = f'{key[0]}/{key[1]}'
    if sorted(recovery.get('retained_completed_slots', {}).get(label, [])) != sorted(old_valid):
        raise ValueError('T018 v36 retained slots differ from v35')
    for name in old_valid:
        if (old_work / 'slots' / name).read_bytes() != (new_work / 'slots' / name).read_bytes():
            raise ValueError(f'T018 v36 changed retained vote: {name}')
    added = sorted(new_valid.keys() - old_valid)
    if added != ['0002-r1.json', '0002-r2.json'] \
            or any(new_valid[name].get('verdict') != 'UNKNOWN' for name in added):
        raise ValueError(f'T018 v36 new votes must be two UNKNOWN retry slots: {added}')
    return {
        'source_output': old['output'], 'selected_output': new['output'],
        'retained_vote_count': len(old_valid), 'selected_valid_votes': 4,
        'selected_planned_slots': 4, 'selected_status': new['status'],
        'added_slots': added, 'added_verdicts': ['UNKNOWN', 'UNKNOWN'],
        'same_judge_independent_calls': True, 'step_votes_reused': False,
    }


def validate_minimax_v37_lineage(current, newer):
    key = 'T092', 'C10#1'
    old = current[key]
    if old['status'] != 'ERROR' or valid_vote_count(key, old):
        raise ValueError('T092 v37 must preserve the old zero-vote ERROR until completion')
    output = ROOT / 'output-minimax-t092-c10-1-infrastructure-v37'
    recovery = read(MINIMAX_TARGETED_V37_PRIORITY_OUTPUTS[output]).get('v37_recovery', {})
    expected_fields = {
        'reuse_from': old['output'], 'new_output': str(output),
        'judge_model': 'MiniMax-M3.1-Flash', 'other_judge_models_allowed': False,
        'full_parent_double_judgment': True, 'expected_double_judgment_slots': 22,
        'valid_vote_parents_in_scope': 0, 'valid_votes_in_scope': 0,
        'new_parent_has_old_votes': False, 'no_vote_mixing': True,
        'migrate_step_judgments': False, 'included_parents': 1,
        'historical_tickets_modified': False,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T092 v37 manifest mismatch for {field}: {recovery.get(field)!r}')
    if key in newer and newer[key]['judge'] != 'MiniMax-M3.1-Flash':
        raise ValueError('T092 v37 would mix non-MiniMax judgments')
    t092_audit = {
        'source_output': old['output'], 'selected_output': str(output),
        'source_status': old['status'], 'source_valid_votes': 0,
        'published_status': newer.get(key, {}).get('status', 'NOT_PUBLISHED'),
        'step_votes_reused': False,
    }

    key = 'T097', 'C10#1'
    old = current[key]
    if old['status'] != 'NEEDS_RETRY' or valid_vote_count(key, old) != 17:
        raise ValueError('T097 v37 must preserve the old 17/18 parent until fresh completion')
    output = ROOT / 'output-minimax-t097-c10-1-retry-v37-key2'
    failed_key1_output = ROOT / 'output-minimax-t097-c10-1-retry-v37'
    recovery = read(MINIMAX_TARGETED_V37_PRIORITY_OUTPUTS[output]).get('v37_recovery', {})
    expected_fields = {
        'source_output': old['output'], 'new_output': str(failed_key1_output),
        'source_selected_attempt': old.get('selected_attempt', '.'),
        'source_planned_slots': 18, 'source_completed_slots': 17,
        'judge_model': 'MiniMax-M3.1-Flash', 'other_judge_models_allowed': False,
        'fresh_review': True, 'fresh_capture': True, 'fresh_judgment': True,
        'review_reuse': False, 'capture_reuse': False,
        'reuse_acquisition': False, 'reuse_from': None,
        'full_parent_double_judgment': True, 'expected_double_judgment_slots': 18,
        'source_valid_votes_preserved_in_history': 17,
        'valid_vote_parents_in_scope': 0, 'valid_votes_in_scope': 0,
        'new_parent_has_old_votes': False, 'preserve_valid_same_judge_votes': False,
        'no_vote_mixing': True, 'migrate_step_judgments': False,
        'migrate_minimax_judgments': False, 'included_parents': 1,
        'historical_tickets_modified': False,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T097 v37 manifest mismatch for {field}: {recovery.get(field)!r}')
    if not Path(recovery.get('prebuilt_candidates', '')).is_file():
        raise ValueError('T097 v37 prebuilt candidate registry is missing')
    if key in newer:
        selected = newer[key]
        if selected['judge'] != 'MiniMax-M3.1-Flash':
            raise ValueError('T097 v37 would mix non-MiniMax judgments')
        if selected['status'] == 'COMPLETED' and (
                valid_vote_count(key, selected) != 18
                or selected.get('planned_slots') != 18 or selected.get('completed_slots') != 18):
            raise ValueError('T097 v37 key2 COMPLETED parent must contain exactly eighteen fresh valid votes')
    t097_audit = {
        'source_output': old['output'], 'selected_output': str(output),
        'source_status': old['status'], 'source_valid_votes': 17,
        'source_planned_slots': 18, 'published_status': newer.get(key, {}).get('status', 'NOT_PUBLISHED'),
        'selected_valid_votes': valid_vote_count(key, newer[key]) if key in newer else 0,
        'selected_planned_slots': newer.get(key, {}).get('planned_slots'),
        'fresh_review': True, 'fresh_capture': True, 'fresh_judgment': True,
        'migrate_old_17_votes': False, 'step_votes_reused': False,
        'failed_key1_resource_output': str(failed_key1_output),
        'failed_key1_resource_only': True,
    }
    return {'t092_infrastructure': t092_audit, 't097_fresh_lineage': t097_audit}


def validate_minimax_v38_lineage(current, newer):
    key = 'T121', 'C10#7'
    old = current[key]
    if old['status'] != 'NEEDS_ATTENTION' or valid_vote_count(key, old) != 2:
        raise ValueError('T121 v38 must preserve the old NEEDS_ATTENTION/a02 history until completion')
    output = ROOT / 'output-minimax-t121-c10-7-prebuilt-v38'
    recovery = read(MINIMAX_TARGETED_V38_PRIORITY_OUTPUTS[output]).get('v38_recovery', {})
    expected_fields = {
        'source_output': old['output'], 'fresh_output': str(output),
        'source_selected_attempt': old.get('selected_attempt', '.'),
        'source_a02_valid_votes': 2, 'source_a02_verdicts': ['PASS', 'PASS'],
        'source_a03_valid_votes': 0,
        'judge_model': 'MiniMax-M3.1-Flash', 'other_judge_models_allowed': False,
        'fresh_review': True, 'fresh_capture': True, 'fresh_judgment': True,
        'review_reuse': False, 'capture_reuse': False,
        'full_parent_double_judgment': True, 'expected_double_judgment_slots': 4,
        'expected_a02_fresh_judgment_slots': 2, 'expected_a03_fresh_judgment_slots': 2,
        'a03_expected_verdict': 'UNKNOWN', 'a03_verdict_host_forced': False,
        'source_valid_a02_votes_preserved_in_history': 2,
        'historical_a02_votes_migrated': False,
        'valid_vote_parents_in_scope': 0, 'valid_votes_in_scope': 0,
        'new_parent_has_old_votes': False, 'no_vote_mixing': True,
        'migrate_step_judgments': False, 'migrate_minimax_judgments': False,
        'reuse_from': None, 'reuse_acquisition': False, 'included_parents': 1,
        'historical_tickets_modified': False,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T121 v38 manifest mismatch for {field}: {recovery.get(field)!r}')
    if not Path(recovery.get('prebuilt_candidates', '')).is_file():
        raise ValueError('T121 v38 prebuilt candidate registry is missing')
    a02_atom = recovery['source_a02_atom']
    for value in recovery['source_a02_slots']:
        slot = read(value)
        if slot.get('judgment_completed') is not True or slot.get('atom_id') != a02_atom \
                or slot.get('verdict') != 'PASS':
            raise ValueError(f'T121 v38 source a02 ticket is not a valid PASS: {value}')
    added_verdicts = []
    if key in newer:
        new = newer[key]
        votes = valid_vote_count(key, new)
        if new['judge'] != 'MiniMax-M3.1-Flash':
            raise ValueError('T121 v38 would mix non-MiniMax judgments')
        if new['status'] == 'COMPLETED' and (
                votes != 4 or new.get('planned_slots') != 4 or new.get('completed_slots') != 4):
            raise ValueError('T121 v38 COMPLETED parent must contain four fresh valid votes')
        work = Path(new['output']) / key[0] / key[1] / new.get('selected_attempt', '.') / 'slots'
        slots = [read(path) for path in work.glob('*.json') if read(path).get('judgment_completed') is True]
        if any(slot.get('atom_id') not in {a02_atom, recovery['source_a03_atom']} for slot in slots):
            raise ValueError('T121 v38 contains votes outside a02/a03')
        a03 = [slot for slot in slots if slot.get('atom_id') == recovery['source_a03_atom']]
        if any(slot.get('verdict') != 'UNKNOWN' for slot in a03):
            raise ValueError('T121 v38 a03 fresh votes must be UNKNOWN')
        if new['status'] == 'COMPLETED' and (
                sum(slot.get('atom_id') == a02_atom for slot in slots) != 2 or len(a03) != 2):
            raise ValueError('T121 v38 COMPLETED parent must have two fresh a02 and two fresh a03 votes')
        added_verdicts = [slot.get('verdict') for slot in a03]
    return {
        'source_output': old['output'], 'selected_output': str(output),
        'source_status': old['status'], 'source_a02_valid_votes': 2,
        'historical_a02_votes_migrated': False,
        'published_status': newer.get(key, {}).get('status', 'NOT_PUBLISHED'),
        'selected_valid_votes': valid_vote_count(key, newer[key]) if key in newer else 0,
        'selected_planned_slots': 4, 'a03_verdicts': added_verdicts,
        'fresh_review': True, 'fresh_capture': True, 'fresh_judgment': True,
        'step_votes_reused': False,
    }


def validate_t009_v29_lineage(minimax_v21, newer):
    key = 'T009', 'C5#8'
    if key not in minimax_v21 or key not in newer:
        raise ValueError('T009 v29 requires v21 and targeted v29 parent records')
    older, new = minimax_v21[key], newer[key]
    if older['judge'] != 'MiniMax-M3.1-Flash' or new['judge'] != older['judge']:
        raise ValueError('T009 v29 would mix non-MiniMax judgments')
    older_votes = valid_vote_count(key, older)
    new_votes = valid_vote_count(key, new)
    if older_votes != 14 or new_votes < older_votes:
        raise ValueError(f'T009 v29 valid-vote regression: v21={older_votes}, selected={new_votes}')
    recovery = read(ROOT / 'manifest-minimax-t009-c5-8-retry-v29.json').get('v29_recovery', {})
    expected_fields = {
        'reuse_from': older['output'], 'new_output': new['output'],
        'source_status': older['status'],
        'source_selected_attempt': older.get('selected_attempt'),
        'source_planned_slots': older.get('planned_slots'),
        'source_completed_slots': older_votes,
        'judge_model': new['judge'], 'other_judge_models_allowed': False,
        'full_parent_double_judgment': True,
        'valid_vote_parents_in_scope': 1, 'valid_votes_in_scope': older_votes,
        'migrate_step_judgments': False, 'v27_v28_new_valid_votes_for_parent': 0,
        'step_in_flight_parent_overlap': False,
    }
    for field, expected in expected_fields.items():
        if recovery.get(field) != expected:
            raise ValueError(f'T009 v29 manifest mismatch for {field}: {recovery.get(field)!r}')
    older_work = Path(older['output']) / key[0] / key[1] / older.get('selected_attempt', '.')
    new_work = Path(new['output']) / key[0] / key[1] / new.get('selected_attempt', '.')
    retained = sorted(
        path.name for path in (older_work / 'slots').glob('*.json')
        if read(path).get('judgment_completed') is True)
    parent_label = f'{key[0]}/{key[1]}'
    if sorted(recovery.get('retained_completed_slots', {}).get(parent_label, [])) != retained:
        raise ValueError('T009 v29 retained-slot manifest does not match all valid v21 votes')
    for name in retained:
        if (older_work / 'slots' / name).read_bytes() != (new_work / 'slots' / name).read_bytes():
            raise ValueError(f'T009 v29 changed a retained MiniMax v21 vote: {name}')
    return {
        'parent': parent_label, 'v21_output': older['output'],
        'selected_output': new['output'], 'selected_status': new['status'],
        'selected_valid_votes': new_votes, 'selected_completed_slots': new.get('completed_slots'),
        'selected_planned_slots': new.get('planned_slots'),
        'retained_v21_vote_count': len(retained), 'step_votes_reused': False,
    }


def apply_minimax_targeted_v29_priority(minimax_v29, minimax_v21, current, preserved_completed):
    expected = {('T165', 'H02'), ('T009', 'C5#8')}
    if set(minimax_v29) != expected:
        raise ValueError(f'MiniMax targeted v29 must publish exactly T165/H02 and T009/C5#8: {set(minimax_v29)}')
    t009_audit = validate_t009_v29_lineage(minimax_v21, minimax_v29)
    t165_key = 'T165', 'H02'
    t165_old, t165_new = current[t165_key], minimax_v29[t165_key]
    if t165_old['status'] != 'NEEDS_RETRY' or valid_vote_count(t165_key, t165_old):
        raise ValueError('T165 v29 must replace the old zero-vote NEEDS_RETRY parent')
    recovery = read(ROOT / 'manifest-minimax-t165-h02-prebuilt-v29.json').get('v29_recovery', {})
    expected_fields = {
        'source_output': t165_old['output'], 'fresh_output': t165_new['output'],
        'judge_model': 'MiniMax-M3.1-Flash', 'other_judge_models_allowed': False,
        'fresh_review': True, 'fresh_capture': True,
        'review_reuse': False, 'capture_reuse': False,
        'full_parent_double_judgment': True, 'expected_double_judgment_slots': 2,
        'valid_vote_parents_in_scope': 0, 'valid_votes_in_scope': 0,
        'new_parent_has_old_votes': False, 'migrate_minimax_judgments': False,
        'reuse_from': None, 'reuse_acquisition': False, 'included_parents': 1,
    }
    for field, expected_value in expected_fields.items():
        if recovery.get(field) != expected_value:
            raise ValueError(f'T165 v29 manifest mismatch for {field}: {recovery.get(field)!r}')
    require_complete_double_judgment(minimax_v29, 'MiniMax targeted v29')
    completed_sources = {
        f'{task}/{parent}': row['output']
        for (task, parent), row in sorted(minimax_v29.items()) if row['status'] == 'COMPLETED'}
    preserved = []
    for key in sorted(minimax_v29):
        old, new = current[key], minimax_v29[key]
        if old['judge'] != new['judge'] or new['judge'] != 'MiniMax-M3.1-Flash':
            raise ValueError(f'MiniMax current -> targeted v29 would mix judges for {key}')
        for field in ('source', 'specification', 'checkpoint'):
            if old.get(field) != new.get(field):
                raise ValueError(f'MiniMax current -> targeted v29 {field} mismatch for {key}')
        if old['status'] == 'COMPLETED' and new['status'] != 'COMPLETED':
            preserved.append(f'{key[0]}/{key[1]}')
            preserved_completed.append({
                'task': key[0], 'parent': key[1],
                'preserved_output': old['output'], 'pending_output': new['output'],
                'pending_status': new['status'], 'older_source': 'MiniMax current through v28',
                'newer_source': 'MiniMax targeted v29 priority',
            })
            del minimax_v29[key]
    current.update(minimax_v29)
    return {
        't009_lineage': t009_audit,
        't165_source_output': t165_old['output'],
        't165_selected_output': current[t165_key]['output'],
        't165_selected_status': current[t165_key]['status'],
        'completed_sources': completed_sources,
        'effective_sources': {
            f'{task}/{parent}': {'output': row['output'], 'status': row['status']}
            for (task, parent), row in sorted(minimax_v29.items())},
        'preserved_completed_parents': preserved,
        'preserved_completed_count': len(preserved),
        'whole_parent_replacement': True,
    }


def checked_evidence_path(value, description):
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise ValueError(f'{description} must be a nonempty root-relative path: {value!r}')
    path = (ROOT / value).resolve()
    try:
        path.relative_to(ROOT.resolve())
    except ValueError as error:
        raise ValueError(f'{description} escapes the evaluation root: {value}') from error
    if not path.exists():
        raise ValueError(f'{description} does not exist: {value}')
    return path


def review_evidence_path(value, description):
    if not isinstance(value, str) or not value:
        raise ValueError(f'{description} must be a nonempty path: {value!r}')
    path = Path(value)
    if path.is_absolute():
        resolved = path.resolve()
        try:
            resolved.relative_to(ROOT.resolve())
        except ValueError as error:
            raise ValueError(f'{description} escapes the evaluation root: {value}') from error
        if not resolved.exists():
            raise ValueError(f'{description} does not exist: {value}')
        return resolved
    return checked_evidence_path(value, description)


def original_evidence_path(value):
    return (ROOT / value).resolve()


def rubric_contract_review_metrics(atom_cases):
    reviews = {}
    registry_counts = {}
    for path, items_field in RUBRIC_CONTRACT_REVIEW_REGISTRIES.items():
        registry = read(path)
        if registry.get('schema') != 'hardbench37-rubric-contract-review/v1':
            raise ValueError(f'Unexpected rubric contract review schema: {path}')
        if registry.get('root') != str(ROOT):
            raise ValueError(f'Rubric contract review root does not match the evaluation root: {path}')
        items = registry.get(items_field)
        if not isinstance(items, list):
            raise ValueError(f'Rubric contract review entries are not a list: {path}/{items_field}')
        registry_counts[path.name] = len(items)
        for item in items:
            key = tuple(item.get(field) for field in ('task', 'parent', 'atom', 'case'))
            if any(not isinstance(value, str) or not value for value in key):
                raise ValueError(f'Invalid rubric contract review atom/case identity in {path}: {key}')
            if key in reviews:
                previous_path, _ = reviews[key]
                raise ValueError(f'Duplicate rubric contract review for {key}: {previous_path} and {path}')
            action = item.get('recommended_action')
            if action not in RUBRIC_CONTRACT_REVIEW_ACTIONS:
                raise ValueError(f'Invalid rubric contract review action for {key}: {action}')
            if item.get('classification', action) != action:
                raise ValueError(f'Rubric contract review classification/action mismatch for {key}')
            confidence = item.get('confidence')
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
                raise ValueError(f'Invalid rubric contract review confidence for {key}: {confidence!r}')
            if not isinstance(item.get('reason'), str) or not item['reason'].strip():
                raise ValueError(f'Missing rubric contract review reason for {key}')
            if not isinstance(item.get('source_evidence'), list):
                raise ValueError(f'Missing rubric contract review source evidence for {key}')
            if key in atom_cases:
                entries = atom_cases[key]
                if 'scenario' in item and item['scenario'] != entries[0].get('scenario'):
                    raise ValueError(f'Rubric contract review scenario mismatch for {key}')
                if 'event_requirement' in item and item['event_requirement'] != entries[0].get('event_requirement'):
                    raise ValueError(f'Rubric contract review event requirement mismatch for {key}')
            reviews[key] = path, item

    expected = set(atom_cases)
    missing = sorted(expected - set(reviews))
    out_of_scope = sorted(set(reviews) - expected)
    if missing or out_of_scope:
        raise ValueError(f'Rubric contract review coverage mismatch; missing={missing}, out_of_scope={out_of_scope}')

    counts = {action: 0 for action in RUBRIC_CONTRACT_REVIEW_ACTIONS}
    atom_lists = {action: [] for action in RUBRIC_CONTRACT_REVIEW_ACTIONS}
    parent_sets = {action: set() for action in RUBRIC_CONTRACT_REVIEW_ACTIONS}
    for key in sorted(reviews):
        task, parent, atom, case = key
        _, item = reviews[key]
        action = item['recommended_action']
        counts[action] += 1
        atom_lists[action].append({'task': task, 'parent': parent, 'atom': atom, 'case': case})
        parent_sets[action].add((task, parent))
    return {
        'reviews': reviews,
        'registries': [str(path) for path in RUBRIC_CONTRACT_REVIEW_REGISTRIES],
        'coverage': {
            'expected_atom_case_count': len(expected),
            'reviewed_atom_case_count': len(reviews),
            'registry_atom_case_counts': registry_counts,
            'duplicate_atom_case_count': 0,
            'missing_atom_case_count': len(missing),
            'out_of_scope_atom_case_count': len(out_of_scope),
            'missing_atom_cases': [],
            'out_of_scope_atom_cases': [],
            'complete': True,
        },
        'counts': counts,
        'atom_lists': atom_lists,
        'parent_lists': {
            action: [{'task': task, 'parent': parent} for task, parent in sorted(parent_sets[action])]
            for action in RUBRIC_CONTRACT_REVIEW_ACTIONS
        },
    }


def t121_h04_reviewed_unknown_overlay(atom_cases, contract_review):
    registry = read(T121_H04_FINAL_REVIEW)
    if registry.get('schema') != 'hardbench37-t121-h04-final-review/v1' \
            or registry.get('root') != str(ROOT):
        raise ValueError('Invalid T121/H04 final review schema/root')
    subject = registry['subject']
    key = tuple(subject.get(field) for field in ('task', 'parent', 'atom', 'case'))
    if key != ('T121', 'H04', 'T121.cp10.H04.a01', 'case-1') or key not in atom_cases:
        raise ValueError(f'T121/H04 review has an invalid scope: {key}')
    entries = sorted(atom_cases[key], key=lambda row: row['repeat'])
    if len(entries) != 2 or [row['repeat'] for row in entries] != [1, 2]:
        raise ValueError('T121/H04 review does not reference the original repeat pair')
    if subject['selected_attempt'] != entries[0]['output']:
        raise ValueError('T121/H04 selected attempt differs from the original hold')
    review_path, original_review = contract_review['reviews'][key]
    prior = registry['prior_state']
    if original_review['recommended_action'] != 'KEEP_UNKNOWN_UNOBSERVABLE' \
            or prior.get('contract_review_action') != 'KEEP_UNKNOWN_UNOBSERVABLE' \
            or prior.get('active_after_existing_final_review') is not True \
            or prior.get('event_overlay_remaining_atom_count') != 1:
        raise ValueError('T121/H04 is not the remaining UNKNOWN_UNOBSERVABLE hold')
    if review_evidence_path(prior['contract_review'], 'T121/H04 original review') != review_path.resolve():
        raise ValueError('T121/H04 original review registry mismatch')
    unknown = registry['unknown_review']
    decision = registry['decision']
    current = registry['current_result_and_dual_judge']
    expected_fields = {
        'reviewed_result': 'UNKNOWN', 'unknown_is_fail': False,
        'decisive_fail_certified_by_this_review': False,
    }
    for field, expected in expected_fields.items():
        if unknown.get(field) != expected:
            raise ValueError(f'T121/H04 UNKNOWN review mismatch for {field}')
    if unknown.get('existing_material_sufficient_for_reviewed_unknown') is not True \
            or unknown.get('reviewed_unknown_valid') is not True:
        raise ValueError('T121/H04 lacks sufficient material for reviewed UNKNOWN')
    expected_decisions = {
        'final_decision': 'RELEASE_EVENT_ONLY_HOLD_AS_REVIEWED_UNKNOWN',
        'release_hold': True, 'new_ticket_required': False,
        'new_votes_required': False, 'new_evidence_capture_required': False,
        'original_result_action': 'PRESERVE_UNCHANGED',
        'original_judgments_action': 'PRESERVE_UNCHANGED_AS_HISTORY',
        'original_verdicts_reused_as_final_decisive_fail': False,
        'effective_quality_disposition': 'REVIEWED_UNKNOWN_UNOBSERVABLE',
        'hold_after_downstream_application': False,
    }
    for field, expected in expected_decisions.items():
        if decision.get(field) != expected:
            raise ValueError(f'T121/H04 decision mismatch for {field}')
    if current.get('current_result_status') != 'FAIL' \
            or current.get('original_verdicts') != ['FAIL', 'FAIL']:
        raise ValueError('T121/H04 historical FAIL result is not preserved')
    for vote in current['judgments']:
        original = entries[vote['repeat'] - 1]
        if vote['verdict'] != original['verdict'] \
                or review_evidence_path(vote['path'], 'T121/H04 original vote') \
                != original_evidence_path(original['judgment']):
            raise ValueError(f'T121/H04 original vote mismatch at repeat {vote["repeat"]}')
    for evidence in registry['evidence']:
        review_evidence_path(evidence['path'], f'T121/H04 evidence/{evidence.get("role")}')
    reference_values = [
        ('step-specifications/T121.json', entries[0]['spec']),
        (registry['current_result_and_dual_judge']['result'], None),
    ]
    for value, expected in reference_values:
        resolved = review_evidence_path(value, 'T121/H04 result/spec reference')
        if expected is not None and resolved != original_evidence_path(expected):
            raise ValueError('T121/H04 specification source mismatch')
    row_path = next(
        item['path'] for item in registry['evidence'] if item.get('role') == 'runtime_row')
    if review_evidence_path(row_path, 'T121/H04 runtime row') \
            != original_evidence_path(entries[0]['row']):
        raise ValueError('T121/H04 runtime row mismatch')
    return {
        'task': key[0], 'parent': key[1], 'atom': key[2], 'case': key[3],
        'group': 'independent-t121-h04', 'registry': str(T121_H04_FINAL_REVIEW),
        'original_repeats': [1, 2], 'original_verdicts': ['FAIL', 'FAIL'],
        'original_vote_paths': [row['judgment'] for row in entries],
        'accepted': True, 'release_event_only': True,
        'review_action': 'RELEASE_EVENT_ONLY',
        'vote_action': 'REVIEWED_UNKNOWN_UNOBSERVABLE',
        'terminal_outcome': 'UNKNOWN',
        'original_result_status': 'FAIL',
        'new_votes_required': False, 'new_evidence_capture_required': False,
        'historical_tickets_modified': False,
    }


def validate_final_review_images(group, item, entries, key):
    for field in ('direct_proof', 'state_image_direct_proof', 'state_image_sufficient'):
        if field in item and item[field] is not True:
            raise ValueError(f'Final review explicitly denies direct image proof for {key}: {field}')
    if group == 2 and item.get('state_image_direct_proof') is not True:
        raise ValueError(f'Final review lacks explicit direct image proof for {key}')
    if item.get('hold') is True or item.get('release_hold') is False:
        raise ValueError(f'Final review image acceptance contradicts an explicit hold for {key}')
    if group == 1:
        images = item['evidence']['result'].get('images')
    elif group == 2:
        images = item.get('image_evidence')
    else:
        images = item['contract_evidence'].get('images')
    if not isinstance(images, list) or not images:
        raise ValueError(f'Final review has no image evidence for {key}')

    works = {review_evidence_path(entry['output'], f'Final image work for {key}') for entry in entries}
    rows = {review_evidence_path(entry['row'], f'Final image row for {key}') for entry in entries}
    if len(works) != 1 or len(rows) != 1:
        raise ValueError(f'Final review images refer to different selected captures for {key}')
    work, row_path = works.pop(), rows.pop()
    try:
        relative_row = row_path.relative_to(work / 'capture-runs')
    except ValueError as error:
        raise ValueError(f'Final review row is outside the selected capture for {key}') from error
    if len(relative_row.parts) != 3 or relative_row.parts[1] != 'rows':
        raise ValueError(f'Final review row has no selected capture identity for {key}')
    capture = row_path.parent.parent
    screenshots = {}
    for index, event in enumerate(read(row_path).get('events', [])):
        reference = event.get('screenshot')
        if not reference:
            continue
        canonical, alias = (capture / reference).resolve(), (work / reference).resolve()
        if not canonical.is_relative_to(capture) or not alias.is_relative_to(work):
            raise ValueError(f'Final review screenshot escapes its selected capture for {key}')
        screenshots[index] = canonical, alias
    for image in images:
        if group in {1, 2}:
            if not isinstance(image, dict):
                raise ValueError(f'Final review image must contain a path for {key}')
            value = image.get('path')
        else:
            value = image
        image_path = review_evidence_path(value, f'Final image for {key}')
        if not image_path.is_file():
            raise ValueError(f'Final review image is not a file for {key}: {value}')
        event_index = image.get('event_index') if isinstance(image, dict) else None
        if event_index is not None and type(event_index) is not int:
            raise ValueError(f'Final review image event index is invalid for {key}')
        matches = [canonical for index, (canonical, alias) in screenshots.items()
                   if (event_index is None or event_index == index)
                   and image_path in {canonical, alias}]
        if not matches or not matches[0].is_file():
            raise ValueError(f'Final review image is not in the selected capture row for {key}: {value}')
        if image_path != matches[0] and _read_bytes(image_path) != _read_bytes(matches[0]):
            raise ValueError(f'Final review image alias differs from its selected capture for {key}: {value}')
    return {
        'image_count': len(images), 'selected_capture': str(capture),
        'historical_hash_verification': 'NOT_PERFORMED',
        'limitation': 'Capture-row membership and current alias bytes checked only; without a '
                      'verified historical image hash this is not historical tamper detection.',
    }


def final_review_overlay(atom_cases, contract_review):
    fields = {1: 'items', 2: 'reviews', 3: 'decisions', 4: 'items'}
    reviews = {}
    released = set()
    group_counts = {}
    for group, path in RUBRIC_FINAL_REVIEW_REGISTRIES.items():
        registry = read(path)
        if registry.get('schema') != 'hardbench37-rubric-contract-final-review/v1' \
                or registry.get('root') != str(ROOT):
            raise ValueError(f'Invalid final review schema/root: {path}')
        source_review = registry.get('source_review', registry.get('source_review_file'))
        source_path = ROOT / f'rubric-contract-review-group-{group}-20261113.json'
        if review_evidence_path(source_review, f'Final review source for group {group}') != source_path.resolve():
            raise ValueError(f'Final review source mismatch for group {group}')
        expected = {
            key for key, (review_path, review) in contract_review['reviews'].items()
            if review_path.name == source_path.name
            and review['recommended_action'] == 'REVIEW_CONTRACT_STATE_IMAGE_ALTERNATIVE'}
        seen = set()
        for item in registry[fields[group]]:
            key = tuple(item.get(field) for field in ('task', 'parent', 'atom', 'case'))
            if key not in expected or key not in atom_cases:
                raise ValueError(f'Final review item is outside its assigned alternative scope: {group}/{key}')
            if key in reviews:
                raise ValueError(f'Duplicate final review atom/case: {key}')
            seen.add(key)
            entries = sorted(atom_cases[key], key=lambda row: row['repeat'])
            original = {row['repeat']: row for row in entries}
            if group == 1:
                evidence = item['evidence']
                votes = [(row['repeat'], row['verdict'], row['path']) for row in evidence['judgments']]
                references = {
                    'row': [evidence['result']['row']], 'runtime': [evidence['result']['runtime']],
                    'spec': [evidence['specification']['path']],
                }
                handling = item['ticket_handling']
                accepted = item.get('accept_alternative') is True and item.get('hold') is False
                if accepted and (
                        handling.get('reuse_original_double_votes') is not True
                        or handling.get('new_votes_required') is not False
                        or handling.get('new_evidence_capture_required') is not False):
                    raise ValueError(f'Group 1 accepted item does not reuse the original pair safely: {key}')
            elif group == 2:
                disposition = item['dual_judge_disposition']
                votes = [(row['repeat'], row['verdict'], row['path']) for row in disposition['votes']]
                if any(row.get('valid') is not True for row in disposition['votes']):
                    raise ValueError(f'Group 2 references an invalid original vote: {key}')
                references = {
                    'row': [row['path'] for row in item['state_evidence']],
                    'spec': [row['path'] for row in item['semantic_evidence']
                             if '/specifications/' in row['path'] or '/step-specifications/' in row['path']],
                }
                accepted = item.get('decision') == 'ACCEPT' and item.get('hold') is False
                if accepted and disposition.get('original_votes_retained') is not True:
                    raise ValueError(f'Group 2 accepted item does not retain the original pair: {key}')
            elif group == 3:
                dual = item['existing_dual_judge']
                votes = [(repeat, verdict, path) for repeat, verdict, path in zip(
                    (1, 2), dual['verdicts'], dual['paths'])]
                evidence = item['evidence']
                references = {
                    'row': [evidence['row']], 'runtime': [evidence['runtime']['path']],
                    'spec': [evidence['specification']['path']],
                }
                accepted = False
                if item.get('release_hold') is not False \
                        or item.get('hold_status') != 'RETAIN_UNTIL_CONTRACT_ADOPTION_AND_TWO_NEW_VOTES' \
                        or dual.get('valid_under_new_contract_without_rejudgment') is not False:
                    raise ValueError(f'Group 3 item must retain hold until new double judgment: {key}')
            else:
                votes = [(repeat, verdict, path) for repeat, verdict, path in zip(
                    (1, 2), item['preserved_verdicts'], item['judgments'])]
                evidence = item['contract_evidence']
                references = {'row': [evidence['row']], 'spec': [evidence['spec']]}
                accepted = item.get('final_decision') == 'ACCEPT_STATE_IMAGE_ALTERNATIVE' \
                    and item.get('state_image_sufficient') is True
            if sorted((repeat, verdict) for repeat, verdict, _ in votes) \
                    != sorted((row['repeat'], row['verdict']) for row in entries):
                raise ValueError(f'Final review repeat/verdict mismatch for {key}')
            for repeat, verdict, vote_path in votes:
                original_row = original[repeat]
                if verdict != original_row['verdict'] \
                        or review_evidence_path(vote_path, f'Final vote for {key}') \
                        != original_evidence_path(original_row['judgment']):
                    raise ValueError(f'Final review original vote mismatch for {key}/repeat-{repeat}')
            for field, values in references.items():
                if not values:
                    raise ValueError(f'Final review has no {field} source for {key}')
                expected_paths = {original_evidence_path(row[field]) for row in entries}
                for value in values:
                    if review_evidence_path(value, f'Final {field} for {key}') not in expected_paths:
                        raise ValueError(f'Final review {field} source mismatch for {key}: {value}')
            release = group in {1, 2, 4} and accepted
            image_validation = validate_final_review_images(group, item, entries, key) if release else None
            if release:
                released.add(key)
            reviews[key] = {
                'task': key[0], 'parent': key[1], 'atom': key[2], 'case': key[3],
                'group': group, 'registry': str(path),
                'original_repeats': [1, 2], 'original_verdicts': [row['verdict'] for row in entries],
                'original_vote_paths': [row['judgment'] for row in entries],
                'accepted': accepted, 'release_event_only': release,
                'review_action': 'RELEASE_EVENT_ONLY' if release else 'RETAIN_EVENT_HOLD',
                'vote_action': ('REUSE_ORIGINAL_PAIR' if release else
                                'NEW_DOUBLE_JUDGMENT_REQUIRED' if group == 3 else 'KEEP_ORIGINAL_PAIR_UNCHANGED'),
            }
            if image_validation is not None:
                reviews[key]['image_evidence_validation'] = image_validation
        if seen != expected:
            raise ValueError(f'Final review coverage mismatch for group {group}: missing={sorted(expected - seen)}')
        group_counts[f'group-{group}'] = {
            'reviewed_atom_case_count': len(seen),
            'released_atom_case_count': len(seen & released),
            'retained_atom_case_count': len(seen - released),
        }
    supplemental = t121_h04_reviewed_unknown_overlay(atom_cases, contract_review)
    supplemental_key = (
        supplemental['task'], supplemental['parent'], supplemental['atom'], supplemental['case'])
    if supplemental_key in released:
        raise ValueError('T121/H04 was already released by a different overlay')
    released.add(supplemental_key)
    reviews[supplemental_key] = supplemental
    remaining = set(atom_cases) - released
    release_actions = {'RELEASE_EVENT_ONLY': len(released)}
    for key in released:
        action = reviews[key]['vote_action']
        release_actions[action] = release_actions.get(action, 0) + 1
    return {
        'release_keys': released,
        'remaining_keys': remaining,
        'reviews': reviews,
        'registries': [
            *(str(path) for path in RUBRIC_FINAL_REVIEW_REGISTRIES.values()), str(T121_H04_FINAL_REVIEW)],
        'coverage': {
            'original_atom_case_count': len(atom_cases),
            'overlay_reviewed_atom_case_count': len(reviews),
            'released_atom_case_count': len(released),
            'remaining_atom_case_count': len(remaining),
            'complete': len(reviews) == 34 and len(released) == 27 and len(remaining) == 34,
        },
        'group_counts': group_counts,
        'release_actions': release_actions,
        'released_atom_cases': [reviews[key] for key in sorted(released)],
        'retained_reviewed_atom_cases': [reviews[key] for key in sorted(set(reviews) - released)],
    }


def hash_bound_review_evidence(record, description):
    if not isinstance(record, dict):
        raise ValueError(f'{description} must contain a path and SHA256')
    path = review_evidence_path(record.get('path'), description)
    if not path.is_file():
        raise ValueError(f'{description} is not a file: {path}')
    raw = _read_bytes(path)
    if hashlib.sha256(raw).hexdigest() != record.get('sha256'):
        raise ValueError(f'{description} SHA256 mismatch: {path}')
    return path, raw


def reviewed_supplemental_quality_holds(current, target):
    """Retain the confirmed T121 contract pending independently of event releases."""
    path = SUPPLEMENTAL_QUALITY_HOLD_REGISTRY
    registry = read(path)
    if registry.get('schema') != 'hardbench37-reviewed-supplemental-quality-holds/v1' \
            or registry.get('root') != str(ROOT) \
            or registry.get('confirmation') != 'area-chair confirmed' \
            or registry.get('quality_only') is not True \
            or registry.get('automatic_release_allowed') is not False:
        raise ValueError('Invalid reviewed supplemental quality registry')
    verification = registry.get('verification', {})
    expected_files = {
        'script': ROOT / 'verify_semantic_findings_20261114.py',
        'output': ROOT / 'semantic-findings-verification-20261114.json',
    }
    artifacts = {}
    for role, expected in expected_files.items():
        resolved, raw = hash_bound_review_evidence(
            verification.get(role), f'Supplemental verification {role}')
        if resolved != expected.resolve():
            raise ValueError(f'Supplemental verification {role} path mismatch')
        artifacts[role] = raw
    proof = json.loads(artifacts['output'])
    if proof.get('schema') != 'semantic-findings-deterministic-verification/1' \
            or proof.get('script') != verification['script']:
        raise ValueError('Supplemental verification script binding mismatch')
    scope = 'T121', 'C10#1', 'T121.cp10.C10#1.a03', 'case-1'
    claim = proof.get('T121', {})
    if (claim.get('atom'), claim.get('case')) != scope[2:] \
            or claim.get('comparison_only') is not True \
            or claim.get('game_verdict') is not None \
            or not claim.get('comparisons'):
        raise ValueError('Supplemental verification scope/evidence mismatch')
    items = registry.get('holds')
    if not isinstance(items, list) or not items:
        raise ValueError('Supplemental registry requires nonempty holds')
    holds = {}
    for item in items:
        key = item.get('task'), item.get('parent')
        if key in holds:
            raise ValueError(f'Duplicate supplemental quality hold: {key}')
        if (*key, item.get('atom'), item.get('case')) != scope \
                or key not in target or key not in current:
            raise ValueError(f'Supplemental quality hold outside confirmed scope: {key}')
        if item.get('quality_status') != 'pending' \
                or item.get('confirmation') != 'area-chair confirmed' \
                or current[key]['status'] != 'COMPLETED':
            raise ValueError(f'Supplemental quality/execution status mismatch: {key}')
        parent = (Path(current[key]['output']) / key[0] / key[1]).resolve()
        selected = (parent / current[key].get('selected_attempt', '.')).resolve()
        if not selected.is_relative_to(parent) \
                or review_evidence_path(item.get('selected_work'), 'Supplemental selected work') != selected:
            raise ValueError(f'Supplemental selected work mismatch: {key}')
        expected = {
            'selected_request': selected / 'request.json',
            'selected_result': selected / 'result.json',
            'original_spec': ROOT / 'specifications' / f'{key[0]}.json',
            'selected_spec': original_evidence_path(current[key]['specification']),
        }
        evidence = item.get('evidence')
        if not isinstance(evidence, list) or not evidence:
            raise ValueError(f'Supplemental hold requires nonempty evidence: {key}')
        evidence_by_role = {}
        for record in evidence:
            role = record.get('role') if isinstance(record, dict) else None
            if not role or role in evidence_by_role:
                raise ValueError(f'Duplicate or missing supplemental evidence role: {key}')
            resolved, raw = hash_bound_review_evidence(record, f'Supplemental evidence {role}')
            evidence_by_role[role] = resolved, raw, record
        if set(evidence_by_role) != {*expected, 'original_vote_r1', 'original_vote_r2'}:
            raise ValueError(f'Supplemental evidence scope mismatch: {key}')
        material_roles = {
            'selected_request': 't121_request', 'selected_result': 't121_result',
            'original_spec': 't121_original_spec', 'selected_spec': 't121_selected_spec',
        }
        for role, expected_path in expected.items():
            resolved, _, record = evidence_by_role[role]
            if resolved != expected_path.resolve():
                raise ValueError(f'Supplemental selected/material path mismatch: {role}')
            material = proof.get('materials', {}).get(material_roles[role], {})
            if material.get('sha256') != record['sha256'] \
                    or review_evidence_path(material.get('path'), 'Supplemental proof material') != resolved:
                raise ValueError(f'Supplemental verification material binding mismatch: {role}')
        result = json.loads(evidence_by_role['selected_result'][1])
        diagnostics = [diagnostic for row in result['results'] if row['criterion_id'] == key[1]
                       for diagnostic in row.get('diagnostics', [])
                       if (diagnostic.get('atom_id'), diagnostic.get('case_id')) == scope[2:]]
        if len(diagnostics) != 1 or diagnostics[0].get('status') != 'PASS' \
                or diagnostics[0].get('repeat_summary', {}).get('verdicts') != ['PASS', 'PASS']:
            raise ValueError(f'Supplemental original fusion/pair mismatch: {key}')
        votes = diagnostics[0].get('repeat_judgments', [])
        if sorted(vote['repeat'] for vote in votes) != [1, 2]:
            raise ValueError(f'Supplemental original repeat scope mismatch: {key}')
        for vote in votes:
            resolved, raw, _ = evidence_by_role[f'original_vote_r{vote["repeat"]}']
            if resolved != (selected / vote['judgment']).resolve() \
                    or not resolved.is_relative_to(selected) \
                    or vote.get('verdict') != 'PASS' or vote.get('judgment_completed') is not True:
                raise ValueError(f'Supplemental original vote binding mismatch: {key}')
            checks = [check for scene in json.loads(raw)['scenarios'] for check in scene['checks']
                      if (check.get('atom_id'), check.get('case_id')) == scope[2:]]
            if len(checks) != 1 or checks[0].get('status') != 'PASS':
                raise ValueError(f'Supplemental original vote changed: {key}')
        holds[key] = {
            **item, 'evaluation_action': 'HOLD_QUALITY_CERTIFICATION_ONLY',
            'hold_sources': [path.name],
            'verification': verification,
        }
    return holds


def reviewed_coverage_quality_holds(current, target):
    """Retain only the confirmed T151 coverage pending, without rejudging the game."""
    path = REVIEWED_COVERAGE_HOLD_REGISTRY
    registry = read(path)
    if registry.get('schema') != 'hardbench37-reviewed-coverage-quality-holds/v1' \
            or registry.get('root') != str(ROOT) \
            or registry.get('confirmation') != 'area-chair confirmed' \
            or registry.get('quality_only') is not True \
            or registry.get('automatic_release_allowed') is not False:
        raise ValueError('Invalid reviewed coverage quality registry')
    items = registry.get('holds')
    if not isinstance(items, list) or not items:
        raise ValueError('Coverage registry requires nonempty holds')
    scope = 'T151', 'H07', 'T151.cp5.H07.a01', 'case-1'
    holds = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Coverage hold must be an object')
        key = item.get('task'), item.get('parent')
        if key in holds:
            raise ValueError(f'Duplicate reviewed coverage hold: {key}')
        if (*key, item.get('atom'), item.get('case')) != scope \
                or key not in current or key not in target:
            raise ValueError(f'Coverage hold outside confirmed scope: {key}')
        if item.get('quality_status') != 'pending' \
                or item.get('confirmation') != 'area-chair confirmed' \
                or item.get('reason_code') != 'CONFIRMED_INCOMPLETE_ALL_EDGES_COVERAGE' \
                or not isinstance(item.get('reason'), str) or not item['reason'].strip() \
                or current[key]['status'] != 'COMPLETED':
            raise ValueError(f'Coverage quality/execution status mismatch: {key}')
        output = review_evidence_path(current[key]['output'], 'Coverage selected output')
        parent = review_evidence_path(str(output / key[0] / key[1]), 'Coverage parent root')
        attempt = current[key].get('selected_attempt', '.')
        if output != (ROOT / 'output-step1-t151-h07-fresh-v57-poincare').resolve() \
                or attempt != 'acquisition-attempts/002':
            raise ValueError(f'Invalid coverage selected attempt: {key}')
        selected = (parent / attempt).resolve()
        if not selected.is_relative_to(parent) \
                or review_evidence_path(item.get('selected_work'), 'Coverage selected work') != selected:
            raise ValueError(f'Coverage selected work mismatch: {key}')
        evidence = item.get('evidence')
        if not isinstance(evidence, list) or not evidence:
            raise ValueError(f'Coverage hold requires nonempty evidence: {key}')
        by_role = {}
        for record in evidence:
            role = record.get('role') if isinstance(record, dict) else None
            if not isinstance(role, str) or not role or role in by_role:
                raise ValueError(f'Duplicate or missing coverage evidence role: {key}')
            resolved, raw = hash_bound_review_evidence(record, f'Coverage evidence {role}')
            by_role[role] = resolved, raw, record
        roles = {
            'frozen_parent', 'frozen_batch', 'selected_request', 'selected_result',
            'selected_plan', 'selected_runtime', 'selected_spec', 'selected_source',
            'original_vote_r1', 'original_vote_r2', 'independent_review',
        }
        if set(by_role) != roles:
            raise ValueError(f'Coverage evidence scope mismatch: {key}')
        frozen = json.loads(by_role['frozen_parent'][1])
        batch = json.loads(by_role['frozen_batch'][1])
        task = frozen.get('task', {})
        entry = task.get('entry')
        if frozen.get('parent_id') != key[1] or task.get('id') != key[0] \
                or task.get('checkpoint') != 5 or task.get('parent_ids') != [key[1]] \
                or frozen.get('batch') != batch \
                or not isinstance(entry, str) or not entry or Path(entry).is_absolute():
            raise ValueError(f'Coverage frozen parent/batch mismatch: {key}')
        source = (selected / 'source' / entry).resolve()
        if not source.is_relative_to(selected / 'source'):
            raise ValueError(f'Coverage source entry escapes selected source: {key}')
        expected = {
            'frozen_parent': parent / 'frozen-parent.json',
            'frozen_batch': output / 'frozen-batch.json',
            'selected_request': selected / 'request.json',
            'selected_result': selected / 'result.json',
            'selected_plan': selected / 'plan.json',
            'selected_runtime': selected / 'runtime.json',
            'selected_spec': review_evidence_path(current[key]['specification'], 'Coverage selected spec'),
            'selected_source': source,
            'independent_review': T151_COVERAGE_REVIEW_REPORT,
        }
        for role, expected_path in expected.items():
            if by_role[role][0] != expected_path.resolve():
                raise ValueError(f'Coverage selected/material path mismatch: {role}')
        spec_sha256 = by_role['selected_spec'][2]['sha256']
        source_sha256 = by_role['selected_source'][2]['sha256']
        if review_evidence_path(task.get('specification'), 'Coverage frozen spec') != expected['selected_spec'] \
                or batch.get('specifications', {}).get(key[0]) != spec_sha256 \
                or batch.get('sources', {}).get(key[0], {}).get(entry) != source_sha256:
            raise ValueError(f'Coverage frozen spec/source binding mismatch: {key}')
        report = json.loads(by_role['independent_review'][1])
        report_scope = report.get('scope', {})
        recommendation = report.get('recommendation', {})
        if report.get('schema') != 'independent-semantic-quality-review/v1' \
                or tuple(report_scope.get(field) for field in ('task', 'parent', 'atom_id', 'case_id')) != scope \
                or report_scope.get('candidate') != 'v57-poincare/acquisition-attempts/002' \
                or report_scope.get('original_output') != str(output) \
                or report_scope.get('candidate_directory') != str(selected):
            raise ValueError('Coverage independent review scope/selection mismatch')
        if recommendation.get('quality_hold_recommended') is not True \
                or recommendation.get('recommended_state') != 'pending' \
                or recommendation.get('recommended_reason_code') != 'universal_pass_scope_not_established' \
                or 'game_verdict' not in recommendation or recommendation['game_verdict'] is not None \
                or recommendation.get('game_failure_proven') is not False \
                or recommendation.get('incorrect_game_verdict_polarity_proven') is not False \
                or recommendation.get('advisory_only') is not True \
                or recommendation.get('original_conclusion') != ['PASS', 'PASS'] \
                or recommendation.get('original_host_validation') != [True, True] \
                or recommendation.get('original_processing_status') != 'COMPLETED':
            raise ValueError('Coverage review must recommend quality pending, not a game verdict')
        facts = report.get('facts', {})
        accepted = facts.get('accepted_tickets', [])
        if len(accepted) != 2 or sorted(row.get('repeat', 0) for row in accepted) != [1, 2]:
            raise ValueError('Coverage review original ticket scope mismatch')
        report_paths = {
            'manifest': ROOT / 'manifest-step1-t151-h07-fresh-v57-poincare.json',
            'preparation_audit': ROOT / 'preparation-step1-t151-h07-v57-poincare.json',
            'step_spec': expected['selected_spec'],
            'original_spec': ROOT / 'specifications/T151.json',
            'frozen_batch': expected['frozen_batch'], 'frozen_parent': expected['frozen_parent'],
            'acquisition_ledger': parent / 'acquisition-attempts.json',
            'candidate_request': expected['selected_request'], 'plan': expected['selected_plan'],
            'acquisition_review': selected / 'review.json', 'runtime': expected['selected_runtime'],
            'capture_receipt': selected / 'capture-completed.json',
            'result': expected['selected_result'], 'validation_status': selected / 'validation-status.json',
            'game_source': Path(task['source']) / entry,
            'original_three': Path(task['source']) / 'assets/_shared/three/build/three.min.js',
            'atomic_scene_code': T151_COVERAGE_REVIEW_ACTOR / 'app/services/atomic_scene.py',
            'scene_harness_code': T151_COVERAGE_REVIEW_ACTOR / 'app/services/scene_harness.py',
        }
        call_ids = set()
        for ticket in accepted:
            repeat, call_id = ticket['repeat'], ticket.get('invocation_id')
            if not isinstance(call_id, str) or not call_id or Path(call_id).name != call_id \
                    or call_id in {'.', '..'} or call_id in call_ids \
                    or ticket.get('status') != 'PASS' \
                    or any(ticket.get(field) is not True for field in ('valid', 'slot_completed', 'host_valid')):
                raise ValueError('Coverage review original invocation identity/status mismatch')
            call_ids.add(call_id)
            for suffix in ('ticket', 'slot', 'wire', 'process', 'host_validation'):
                evidence_id = f'r{repeat}_{"host" if suffix == "host_validation" else suffix}'
                if ticket.get(f'{suffix}_evidence_id') != evidence_id:
                    raise ValueError('Coverage review ticket evidence binding mismatch')
            report_paths[f'r{repeat}_ticket'] = by_role[f'original_vote_r{repeat}'][0]
            report_paths[f'r{repeat}_slot'] = selected / f'slots/0001-r{repeat}.json'
            invocation = selected / 'invocations' / call_id
            for suffix, name in {
                    'process': 'process.json', 'request': 'request.json', 'prompt': 'prompt.txt',
                    'wire': 'response-wire.bin', 'host': 'host-validation.json'}.items():
                report_paths[f'r{repeat}_{suffix}'] = invocation / name
        report_files = report.get('evidence_files')
        if not isinstance(report_files, list) or not report_files:
            raise ValueError('Coverage review requires nonempty hash-bound evidence')
        materials = {}
        for record in report_files:
            evidence_id = record.get('id') if isinstance(record, dict) else None
            if evidence_id not in report_paths or evidence_id in materials:
                raise ValueError('Duplicate or unknown coverage review evidence ID')
            # Only these exact frozen paths may be outside ROOT; other loaders stay ROOT-contained.
            value = record.get('path')
            resolved = original_evidence_path(value) if isinstance(value, str) and value else None
            if resolved != report_paths[evidence_id].resolve() or not resolved.is_file():
                raise ValueError(f'Coverage review evidence path mismatch: {evidence_id}')
            raw = _read_bytes(resolved)
            if not raw or hashlib.sha256(raw).hexdigest() != record.get('sha256'):
                raise ValueError(f'Coverage review evidence SHA256 mismatch: {evidence_id}')
            materials[evidence_id] = raw
        if set(materials) != set(report_paths):
            raise ValueError('Coverage review evidence scope mismatch')
        if json.loads(materials['manifest']).get('tasks') != [task] \
                or hashlib.sha256(materials['manifest']).hexdigest() != batch.get('manifest_sha256') \
                or materials['game_source'] != by_role['selected_source'][1] \
                or hashlib.sha256(materials['original_three']).hexdigest() != batch.get(
                    'sources', {}).get(key[0], {}).get('assets/_shared/three/build/three.min.js') \
                or facts.get('frozen_contract', {}).get(
                    'projected_parent_canonical_sha256') != frozen.get('specification_sha256'):
            raise ValueError('Coverage review frozen material binding mismatch')
        request = json.loads(by_role['selected_request'][1])
        checks = request.get('atomic_cases', [])
        if len(checks) != 1 or checks[0].get('criterion_id') != key[1] \
                or (checks[0].get('atom_id'), checks[0].get('case_id')) != scope[2:]:
            raise ValueError(f'Coverage selected request scope mismatch: {key}')
        plan = json.loads(by_role['selected_plan'][1])
        checks = [check for scene in plan.get('scenarios', []) for check in scene.get('atomic_checks', [])]
        runtime = json.loads(by_role['selected_runtime'][1])
        if len(checks) != 1 or checks[0].get('criterion_id') != key[1] \
                or (checks[0].get('atom_id'), checks[0].get('case_id')) != scope[2:] \
                or not isinstance(runtime, list) or not runtime:
            raise ValueError(f'Coverage selected plan/runtime mismatch: {key}')
        result = json.loads(by_role['selected_result'][1])
        if result.get('execution_status') != 'completed' \
                or result.get('runtime_sha256') != by_role['selected_runtime'][2]['sha256'] \
                or result.get('source_sha256', {}).get(entry) != source_sha256 \
                or result.get('spec_sha256') != frozen.get('specification_sha256'):
            raise ValueError(f'Coverage selected result material binding mismatch: {key}')
        diagnostics = [diagnostic for row in result.get('results', []) if row.get('criterion_id') == key[1]
                       for diagnostic in row.get('diagnostics', [])
                       if (diagnostic.get('atom_id'), diagnostic.get('case_id')) == scope[2:]]
        if len(diagnostics) != 1 or diagnostics[0].get('status') != 'PASS' \
                or diagnostics[0].get('repeat_summary', {}).get('verdicts') != ['PASS', 'PASS']:
            raise ValueError(f'Coverage original fusion/pair mismatch: {key}')
        votes = diagnostics[0].get('repeat_judgments', [])
        if sorted(vote.get('repeat') for vote in votes) != [1, 2]:
            raise ValueError(f'Coverage original repeat scope mismatch: {key}')
        vote_paths = set()
        for vote in votes:
            resolved, raw, _ = by_role[f'original_vote_r{vote["repeat"]}']
            name = vote.get('judgment')
            if not isinstance(name, str) or not name \
                    or resolved != (selected / name).resolve() or not resolved.is_relative_to(selected) \
                    or resolved in vote_paths \
                    or (vote.get('atom_id'), vote.get('case_id')) != scope[2:] \
                    or vote.get('scenario_id') != plan['scenarios'][0].get('id') \
                    or vote.get('verdict') != 'PASS' or vote.get('judgment_completed') is not True:
                raise ValueError(f'Coverage original vote binding mismatch: {key}')
            vote_paths.add(resolved)
            parsed = json.loads(raw)
            checks = [check for scene in parsed.get('scenarios', [])
                      for check in scene.get('checks', [])
                      if (check.get('atom_id'), check.get('case_id')) == scope[2:]]
            if parsed.get('valid') is not True or len(checks) != 1 or checks[0].get('status') != 'PASS':
                raise ValueError(f'Coverage original vote changed: {key}')
            repeat = vote['repeat']
            ticket = next(row for row in accepted if row['repeat'] == repeat)
            slot = json.loads(materials[f'r{repeat}_slot'])
            process = json.loads(materials[f'r{repeat}_process'])
            host = json.loads(materials[f'r{repeat}_host'])
            alias = selected / str(vote.get('process', ''))
            if slot != vote or slot.get('accepted_attempt') != 1 \
                    or not alias.resolve().is_relative_to(selected) or not alias.is_file() \
                    or _read_bytes(alias) != materials[f'r{repeat}_process'] \
                    or process.get('invocation_id') != ticket['invocation_id'] \
                    or process.get('invocation') != f'invocations/{ticket["invocation_id"]}' \
                    or process.get('status') != 'completed' \
                    or host.get('invocation_id') != ticket['invocation_id'] \
                    or host.get('valid') is not True or host.get('normalized') != checks[0]:
                raise ValueError('Coverage original slot/process/host binding mismatch')
            for field, suffix in (('request_sha256', 'request'), ('prompt_sha256', 'prompt'),
                                  ('response_sha256', 'wire')):
                if process.get(field) != hashlib.sha256(materials[f'r{repeat}_{suffix}']).hexdigest():
                    raise ValueError(f'Coverage original invocation material mismatch: {field}')

        # Parse the frozen numeric array, never execute the game or accept report-only edge counts.
        source_text = by_role['selected_source'][1].decode('utf-8')
        marker = 'const EDGE_DEFS = '
        if source_text.count(marker) != 1 \
                or 'const EDGES = EDGE_DEFS.map(([a, b], i) => {' not in source_text \
                or 'const e = { id: i, a, b, len:' not in source_text:
            raise ValueError('Coverage native edge identity layout mismatch')
        edge_defs, end = json.JSONDecoder().raw_decode(source_text.split(marker)[1].lstrip())
        if not isinstance(edge_defs, list) or len(edge_defs) != 32 \
                or any(not isinstance(edge, list) or len(edge) != 2
                       or any(type(node) is not int for node in edge) for edge in edge_defs) \
                or len({tuple(sorted(edge)) for edge in edge_defs}) != len(edge_defs) \
                or not source_text.split(marker)[1].lstrip()[end:].startswith(';'):
            raise ValueError('Coverage native edge definitions mismatch')
        native = set(range(len(edge_defs)))
        coverage = facts.get('coverage', {})
        graph = facts.get('source_identity_and_native_graph', {})
        if len(runtime) != 1 or runtime[0].get('id') != coverage.get('scenario_id') \
                or [scene.get('id') for scene in plan.get('scenarios', [])] != [runtime[0].get('id')] \
                or [(check.get('atom_id'), check.get('case_id'), check.get('criterion_id'))
                    for check in runtime[0].get('atomic_checks', [])] != [(*scope[2:], key[1])]:
            raise ValueError('Coverage runtime scenario/scope mismatch')
        samples = [sample for sample in runtime[0].get('samples', [])
                   if sample.get('coverage_scope') == 'render_frame'
                   and sample.get('state', {}).get('scout.mode') == 'edge']
        observed = set()
        for sample in samples:
            edge_id = sample['state'].get('scout.edge.id')
            if type(edge_id) is not int or edge_id not in native:
                raise ValueError('Coverage runtime edge outside native graph')
            observed.add(edge_id)
        missing = native - observed
        if not observed or not missing \
                or graph.get('native_edge_ids') != sorted(native) \
                or graph.get('native_edge_object_count') != len(native) \
                or coverage.get('native_edge_count') != len(native) \
                or coverage.get('observed_edge_ids_from_all_runtime_frame_samples') != sorted(observed) \
                or coverage.get('observed_unique_edge_count') != len(observed) \
                or coverage.get('edge_observation_fraction') != len(observed) / len(native) \
                or coverage.get('unobserved_edge_ids') != sorted(missing) \
                or coverage.get('formal_required_case_count') != 1 \
                or coverage.get('formal_completed_case_count') != 1 \
                or coverage.get('formal_missing_case_ids') != []:
            raise ValueError('Coverage native/observed/unobserved full edge-set mismatch')
        holds[key] = {
            **item, 'evaluation_action': 'HOLD_QUALITY_CERTIFICATION_ONLY',
            'hold_sources': [path.name],
            'coverage_audit': {
                'native_edge_ids': sorted(native), 'observed_edge_ids': sorted(observed),
                'unobserved_edge_ids': sorted(missing), 'game_verdict': None,
                'hash_binding_limit': 'Agreement with the reviewed snapshot, not historical tamper-proofing.',
            },
        }
    return holds


def reviewed_sourceproof_quality_holds(current, target):
    """Retain the reviewed v65 proof defect without changing its accepted FAIL pair."""
    scope = 'T099', 'H12', 'T099.cp10.H12.review27_cover', 'case-1'
    key, scenario = scope[:2], 'h12_melee_opaque_entity_source_absence'
    if key not in current and key not in target:
        return {}
    path = REVIEWED_SOURCEPROOF_HOLD_REGISTRY
    if not path.is_file():
        raise ValueError('Missing reviewed sourceproof quality registry')
    registry = read(path)
    if registry.get('schema') != 'hardbench37-reviewed-sourceproof-quality-holds/v1' \
            or registry.get('root') != str(ROOT) \
            or registry.get('confirmation') != 'area-chair confirmed' \
            or registry.get('quality_only') is not True \
            or registry.get('automatic_release_allowed') is not False:
        raise ValueError('Invalid reviewed sourceproof quality registry')
    items = registry.get('holds')
    if not isinstance(items, list) or not items:
        raise ValueError('Sourceproof registry requires nonempty holds')
    output = (ROOT / 'output-minimax-t099-h12-sourceproof-v65').resolve()
    work = output / key[0] / key[1]
    diagnostic = ROOT / 'diagnostic-t099-h12-formal-v66-lagrange'
    expected = {
        'manifest': ROOT / 'manifest-minimax-t099-h12-sourceproof-v65.json',
        'selected_spec': ROOT / 'step-specifications/T099.json',
        'selected_source': work / 'source/index.html',
        'selected_request': work / 'request.json', 'selected_result': work / 'result.json',
        'selected_plan': work / 'plan.json', 'selected_runtime': work / 'runtime.json',
        'frozen_parent': work / 'frozen-parent.json', 'frozen_batch': output / 'frozen-batch.json',
        'validation_status': work / 'validation-status.json',
        'capture_identity': work / 'scene-capture-identity.json',
        'capture_receipt': work / 'capture-completed.json',
        'independent_review': diagnostic / 'report.json',
        'verification_script': diagnostic / 'verify_offline.py',
    }
    repeat_roles = ('slot', 'parsed', 'process', 'invocation_process', 'host',
                    'request', 'prompt', 'wire', 'invocation_parsed')
    roles = {*expected, *(f'r{repeat}_{role}' for repeat in (1, 2) for role in repeat_roles)}
    holds = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Sourceproof hold must be an object')
        item_key = item.get('task'), item.get('parent')
        if item_key in holds:
            raise ValueError(f'Duplicate reviewed sourceproof hold: {item_key}')
        if (*item_key, item.get('atom'), item.get('case')) != scope \
                or key not in current or key not in target:
            raise ValueError('Sourceproof hold outside confirmed scope')
        row = current[key]
        if item.get('quality_status') != 'pending' \
                or item.get('confirmation') != 'area-chair confirmed' \
                or item.get('reason_code') != 'CONFIRMED_SOURCEPROOF_R1_GEOMETRY_GAP' \
                or not isinstance(item.get('reason'), str) or not item['reason'].strip() \
                or item.get('original_processing_status') != 'COMPLETED' \
                or item.get('original_verdicts') != ['FAIL', 'FAIL'] \
                or 'game_verdict' not in item or item['game_verdict'] is not None \
                or row.get('status') != 'COMPLETED':
            raise ValueError('Sourceproof quality/original execution status mismatch')
        for value, expected_path in (
                (row.get('output'), output), (item.get('selected_output'), output),
                (item.get('selected_work'), work),
                (row.get('specification'), expected['selected_spec'])):
            if review_evidence_path(value, 'Sourceproof selection') != expected_path.resolve():
                raise ValueError('Sourceproof selected output/material mismatch')
        if row.get('selected_attempt', '.') != '.':
            raise ValueError('Sourceproof selected attempt mismatch')
        evidence = item.get('evidence')
        if not isinstance(evidence, list) or not evidence:
            raise ValueError('Sourceproof hold requires nonempty evidence')
        by_role = {}
        for record in evidence:
            role = record.get('role') if isinstance(record, dict) else None
            if role not in roles or role in by_role:
                raise ValueError('Duplicate or unknown sourceproof evidence role')
            resolved, raw = hash_bound_review_evidence(record, f'Sourceproof evidence {role}')
            by_role[role] = resolved, raw, record['sha256']
        if set(by_role) != roles:
            raise ValueError('Sourceproof evidence scope mismatch')
        for role, expected_path in expected.items():
            if by_role[role][0] != expected_path.resolve():
                raise ValueError(f'Sourceproof evidence path mismatch: {role}')
        report = json.loads(by_role['independent_review'][1])
        conclusion = report.get('conclusion', {})
        contract = report.get('frozen_contract', {})
        findings = [finding for finding in report.get('findings', []) if finding.get('id') == 'F01']
        if report.get('schema') != 'independent-formal-sourceproof-audit/v1' \
                or report.get('target') != 'T099/H12' or report.get('formal_output') != str(output) \
                or report.get('status') != 'SUPPORTED_NARROW_FAIL_WITH_R1_PROOF_DEFECT' \
                or (contract.get('atom_id'), contract.get('case_id')) != scope[2:] \
                or report.get('verification', {}).get('script') != str(expected['verification_script']) \
                or conclusion.get('formal_run_finished') is not True \
                or conclusion.get('host_accepted_original_verdicts') != ['FAIL', 'FAIL'] \
                or conclusion.get('narrow_fail_independently_supported') is not True \
                or conclusion.get('two_independently_sound_complete_proofs_certified') is not False \
                or any(conclusion.get(field) is not False for field in (
                    'actual_native_strike_observed', 'actual_target_detour_observed',
                    'actual_clear_side_normal_damage_observed')) \
                or len(findings) != 1 or findings[0].get('severity') != 'P2' \
                or findings[0].get('status') != 'reproduced':
            raise ValueError('Sourceproof independent review scope/defect mismatch')
        for field, role in {
                'verification_script_sha256': 'verification_script', 'manifest_sha256': 'manifest',
                'full_specification_sha256': 'selected_spec', 'source_index_sha256': 'selected_source',
                'formal_result_sha256': 'selected_result'}.items():
            if report.get('evidence_binding', {}).get(field) != by_role[role][2]:
                raise ValueError(f'Sourceproof report material binding mismatch: {role}')
        calls = report.get('freshness_and_original_calls', {})
        if contract.get('full_specification_sha256') != by_role['selected_spec'][2] \
                or calls.get('reviewed_plan_file_sha256') != by_role['selected_plan'][2] \
                or any(calls.get('capture', {}).get(field) != by_role[role][2] for field, role in (
                    ('capture_identity_file_sha256', 'capture_identity'),
                    ('capture_completion_file_sha256', 'capture_receipt'),
                    ('runtime_file_sha256', 'selected_runtime'))):
            raise ValueError('Sourceproof report plan/capture binding mismatch')
        manifest = json.loads(by_role['manifest'][1])
        frozen = json.loads(by_role['frozen_parent'][1])
        batch = json.loads(by_role['frozen_batch'][1])
        task = frozen.get('task', {})
        if manifest.get('tasks') != [task] or task.get('id') != key[0] \
                or task.get('checkpoint') != 10 or task.get('parent_ids') != [key[1]] \
                or task.get('entry') != 'index.html' or frozen.get('parent_id') != key[1] \
                or frozen.get('batch') != batch \
                or review_evidence_path(task.get('specification'), 'Sourceproof frozen spec') \
                != expected['selected_spec'].resolve() \
                or batch.get('manifest_sha256') != by_role['manifest'][2] \
                or batch.get('specifications', {}).get(key[0]) != by_role['selected_spec'][2] \
                or batch.get('sources', {}).get(key[0], {}).get('index.html') != by_role['selected_source'][2] \
                or manifest.get('policy', {}).get('harness', '').split('+', 1)[-1] != row.get('judge'):
            raise ValueError('Sourceproof frozen identity/material mismatch')
        request = json.loads(by_role['selected_request'][1])
        plan = json.loads(by_role['selected_plan'][1])
        runtime = json.loads(by_role['selected_runtime'][1])
        groups = [request.get('atomic_cases', [])]
        if len(plan.get('scenarios', [])) != 1 or not isinstance(runtime, list) or len(runtime) != 1:
            raise ValueError('Sourceproof selected plan/runtime scope mismatch')
        for scene in (plan['scenarios'][0], runtime[0]):
            if scene.get('id') != scenario:
                raise ValueError('Sourceproof selected scenario mismatch')
            groups.append(scene.get('atomic_checks', []))
        if any([(check.get('criterion_id'), check.get('atom_id'), check.get('case_id'))
                for check in checks] != [(key[1], *scope[2:])] for checks in groups):
            raise ValueError('Sourceproof selected request/plan/runtime atom scope mismatch')
        status = json.loads(by_role['validation_status'][1])
        result = json.loads(by_role['selected_result'][1])
        rows = result.get('results', [])
        if status.get('status') != 'COMPLETED' or status.get('parent_id') != key[1] \
                or status.get('selected_attempt') != '.' or result.get('execution_status') != 'completed' \
                or result.get('runtime_sha256') != by_role['selected_runtime'][2] \
                or result.get('source_sha256', {}).get('index.html') != by_role['selected_source'][2] \
                or not frozen.get('specification_sha256') \
                or result.get('spec_sha256') != frozen['specification_sha256'] \
                or len(rows) != 1 or rows[0].get('criterion_id') != key[1] \
                or rows[0].get('scene_status') != 'FAIL' or rows[0].get('judgments_completed') is not True \
                or rows[0].get('required_case_count') != 1 or rows[0].get('completed_case_count') != 1 \
                or rows[0].get('missing_case_ids') != []:
            raise ValueError('Sourceproof original result/material mismatch')
        diagnostics = rows[0].get('diagnostics', [])
        if len(diagnostics) != 1 or diagnostics[0].get('status') != 'FAIL' \
                or (diagnostics[0].get('atom_id'), diagnostics[0].get('case_id')) != scope[2:] \
                or diagnostics[0].get('repeat_summary', {}).get('verdicts') != ['FAIL', 'FAIL']:
            raise ValueError('Sourceproof original fusion/pair mismatch')
        votes = diagnostics[0].get('repeat_judgments', [])
        if len(votes) != 2 or sorted(vote.get('repeat', 0) for vote in votes) != [1, 2]:
            raise ValueError('Sourceproof original repeat scope mismatch')

        def object_sha(value):
            return hashlib.sha256(json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                allow_nan=False).encode()).hexdigest()

        call_ids, wire_hashes, prompt_hashes, request_hashes = set(), set(), set(), set()
        for vote in votes:
            repeat = vote['repeat']
            prefix, name = f'r{repeat}', f'judgment-0001-r{repeat}-a1'
            ticket = calls.get(prefix, {})
            call_id = ticket.get('invocation_id')
            if not isinstance(call_id, str) or not call_id or Path(call_id).name != call_id \
                    or call_id in {'.', '..'} or call_id in call_ids:
                raise ValueError('Sourceproof original invocation identity mismatch')
            call_ids.add(call_id)
            invocation = work / 'invocations' / call_id
            repeat_paths = {
                'slot': work / f'slots/0001-r{repeat}.json',
                'parsed': work / f'{name}-parsed.json', 'process': work / f'{name}-process.json',
                **{role: invocation / filename for role, filename in {
                    'invocation_process': 'process.json', 'host': 'host-validation.json',
                    'request': 'request.json', 'prompt': 'prompt.txt', 'wire': 'response-wire.bin',
                    'invocation_parsed': 'parsed.json'}.items()},
            }
            for role, expected_path in repeat_paths.items():
                if by_role[f'{prefix}_{role}'][0] != expected_path.resolve():
                    raise ValueError(f'Sourceproof original invocation path mismatch: {prefix}_{role}')
            slot = json.loads(by_role[f'{prefix}_slot'][1])
            parsed = json.loads(by_role[f'{prefix}_parsed'][1])
            process = json.loads(by_role[f'{prefix}_process'][1])
            host = json.loads(by_role[f'{prefix}_host'][1])
            scenes = parsed.get('scenarios', [])
            if slot != vote or (vote.get('atom_id'), vote.get('case_id')) != scope[2:] \
                    or vote.get('scenario_id') != scenario or vote.get('repeat') is True \
                    or vote.get('verdict') != 'FAIL' or vote.get('judgment_completed') is not True \
                    or vote.get('accepted_attempt') != 1 or vote.get('attempt_limit') != 1 \
                    or vote.get('first_attempt') != {'valid': True, 'verdict': 'FAIL'} \
                    or vote.get('judgment') != f'{name}-parsed.json' or vote.get('process') != f'{name}-process.json' \
                    or by_role[f'{prefix}_process'][1] != by_role[f'{prefix}_invocation_process'][1] \
                    or by_role[f'{prefix}_parsed'][1] != by_role[f'{prefix}_invocation_parsed'][1] \
                    or parsed.get('valid') is not True or len(scenes) != 1 \
                    or scenes[0].get('id') != scenario or len(scenes[0].get('checks', [])) != 1:
                raise ValueError('Sourceproof original slot/parsed binding mismatch')
            check = scenes[0]['checks'][0]
            if (check.get('atom_id'), check.get('case_id')) != scope[2:] or check.get('status') != 'FAIL' \
                    or check.get('failure_basis') != 'source_proven_missing' \
                    or check.get('missing_feature_evidence', {}).get('scope') != 'necessary_behavior_absent' \
                    or process.get('invocation_id') != call_id or process.get('invocation') != f'invocations/{call_id}' \
                    or process.get('name') != name or process.get('status') != 'completed' \
                    or process.get('http_status') != 200 or process.get('model') != row['judge'] \
                    or process.get('parsed_sha256') != object_sha(parsed) \
                    or host.get('invocation_id') != call_id or host.get('valid') is not True \
                    or host.get('parsed_sha256') != object_sha(parsed) or host.get('normalized') != check \
                    or host.get('normalized_sha256') != object_sha(check) \
                    or ticket.get('verdict') != 'FAIL' or ticket.get('host_valid') is not True \
                    or ticket.get('first_attempt') != 1 or ticket.get('http_status') != 200 \
                    or ticket.get('failure_basis') != 'source_proven_missing' \
                    or ticket.get('process_sha256') != by_role[f'{prefix}_process'][2] \
                    or ticket.get('wire_sha256') != by_role[f'{prefix}_wire'][2]:
                raise ValueError('Sourceproof original process/host/pair binding mismatch')
            for field, role in (('request_sha256', 'request'), ('prompt_sha256', 'prompt'),
                                ('response_sha256', 'wire')):
                if process.get(field) != by_role[f'{prefix}_{role}'][2]:
                    raise ValueError(f'Sourceproof original invocation material mismatch: {field}')
            wire_hashes.add(process['response_sha256'])
            prompt_hashes.add(process['prompt_sha256'])
            request_hashes.add(process['request_sha256'])
        if len(wire_hashes) != 2 or len(prompt_hashes) != 1 or len(request_hashes) != 1:
            raise ValueError('Sourceproof original repeat independence binding mismatch')
        # Event/rubric releases cannot remove this independent quality-only registration.
        holds[key] = {
            **item, 'evaluation_action': 'HOLD_QUALITY_CERTIFICATION_ONLY',
            'hold_sources': [path.name],
            'sourceproof_audit': {
                'finding': 'F01', 'semantic_pair_certified': False, 'game_verdict': None,
                'automatic_release_allowed': False,
                'hash_binding_limit': 'Agreement with the reviewed snapshot, not historical tamper-proofing.',
            },
        }
    return holds


def reviewed_h11_quality_holds(current, target):
    """Keep Carson's citation-quality hold separate from the retained FAIL pair."""
    scope = 'T105', 'H11', 'T105.cp10.H11.a01', 'case-1'
    key, scenario = scope[:2], 'h11_duet_mare_maple_encounter'
    if key not in current and key not in target:
        return {}
    path = REVIEWED_H11_HOLD_REGISTRY
    if not path.is_file():
        raise ValueError('Missing reviewed H11 quality registry')
    registry = read(path)
    if registry.get('schema') != 'hardbench37-reviewed-h11-quality-holds/v1' \
            or registry.get('root') != str(ROOT) \
            or registry.get('confirmation') != 'area-chair confirmed' \
            or registry.get('quality_only') is not True \
            or registry.get('automatic_release_allowed') is not False \
            or not isinstance(registry.get('holds'), list) or len(registry['holds']) != 1:
        raise ValueError('Invalid reviewed H11 quality registry')
    item = registry['holds'][0]
    if not isinstance(item, dict) \
            or (item.get('task'), item.get('parent'), item.get('atom'), item.get('case')) != scope \
            or key not in current or key not in target:
        raise ValueError('H11 quality hold outside confirmed scope')
    row = current[key]
    if item.get('quality_status') != 'pending' \
            or item.get('confirmation') != 'area-chair confirmed' \
            or item.get('reason_code') != 'CONFIRMED_H11_R2_EVENT_CONTENT_MISMATCH' \
            or not isinstance(item.get('reason'), str) or not item['reason'].strip() \
            or item.get('original_processing_status') != 'COMPLETED' \
            or item.get('original_verdicts') != ['FAIL', 'FAIL'] \
            or 'game_verdict' not in item or item['game_verdict'] is not None \
            or row.get('status') != 'COMPLETED' or row.get('selected_attempt', '.') != '.':
        raise ValueError('H11 quality/original execution status mismatch')
    output = (ROOT / 'output-minimax-t105-h11-direction-v66').resolve()
    work = output / key[0] / key[1]
    diagnostic = ROOT / 'diagnostic-t105-h11-formal-v68-carson'
    capture = work / 'capture-runs/8fde51ecc7184e1aa020a1ae850df049'
    expected = {
        'manifest': ROOT / 'manifest-minimax-t105-h11-direction-v66.json',
        'selected_spec': ROOT / 'step-specifications/T105.json',
        'selected_source': work / 'source/index.html',
        'selected_request': work / 'request.json', 'selected_result': work / 'result.json',
        'selected_plan': work / 'plan.json', 'selected_runtime': work / 'runtime.json',
        'frozen_parent': work / 'frozen-parent.json', 'frozen_batch': output / 'frozen-batch.json',
        'validation_status': work / 'validation-status.json',
        'capture_identity': work / 'scene-capture-identity.json',
        'capture_receipt': work / 'capture-completed.json',
        'raw_runtime': capture / 'runtime.json', 'raw_row': capture / f'rows/{scenario}.json',
        **{name: diagnostic / filename for name, filename in {
            'independent_review': 'report.md', 'acceptance': 'acceptance.json',
            'facts': 'evidence-facts.json', 'input_bindings': 'input-bindings.json',
            'review_seal': 'final-bindings.json', 'verification_script': 'audit.py'}.items()},
    }
    # These are the two specific retained a2 calls, not a configurable replacement route.
    calls = {1: '3aaad845e3b74aeeb1904d9fd14b1d81', 2: '04ab04074bf64141ac92e52bd39b6fbc'}
    for repeat, call_id in calls.items():
        name, invocation = f'judgment-0001-r{repeat}-a2', work / 'invocations' / call_id
        expected.update({
            f'r{repeat}_slot': work / f'slots/0001-r{repeat}.json',
            f'r{repeat}_parsed': work / f'{name}-parsed.json',
            f'r{repeat}_process': work / f'{name}-process.json',
            f'r{repeat}_prior_process': work / f'judgment-0001-r{repeat}-a1-process.json',
            f'r{repeat}_prior_wire': work / f'judgment-0001-r{repeat}-a1-response-wire.bin',
            **{f'r{repeat}_{role}': invocation / filename for role, filename in {
                'invocation_process': 'process.json', 'host': 'host-validation.json',
                'request': 'request.json', 'prompt': 'prompt.txt', 'wire': 'response-wire.bin',
                'invocation_parsed': 'parsed.json'}.items()},
        })
    for value, selected in (
            (row.get('output'), output), (item.get('selected_output'), output),
            (item.get('selected_work'), work), (row.get('specification'), expected['selected_spec'])):
        if review_evidence_path(value, 'H11 selection') != selected.resolve():
            raise ValueError('H11 selected output/material mismatch')
    evidence = item.get('evidence')
    if not isinstance(evidence, list) or len(evidence) != len(expected):
        raise ValueError('H11 evidence scope mismatch')
    bound = {}
    for record in evidence:
        role = record.get('role') if isinstance(record, dict) else None
        if role not in expected or role in bound:
            raise ValueError('Duplicate or unknown H11 evidence role')
        resolved = review_evidence_path(record.get('path'), f'H11 evidence {role}')
        # Check the exact allowlist before opening any caller-supplied evidence path.
        if resolved != expected[role].resolve() or any(
                part.lower() in {'data', 'secret', 'secrets'} or 'credential' in part.lower()
                or part.lower().startswith('.env') or part == 'protected-inputs.json'
                for part in resolved.parts):
            raise ValueError(f'H11 evidence path mismatch or excluded path: {role}')
        _, raw = hash_bound_review_evidence(record, f'H11 evidence {role}')
        bound[role] = raw, record['sha256']
    values = {role: json.loads(bound[role][0]) for role in (
        'acceptance', 'facts', 'input_bindings', 'review_seal', 'manifest', 'frozen_parent',
        'frozen_batch', 'selected_request', 'selected_plan', 'selected_runtime', 'raw_runtime',
        'raw_row', 'selected_result', 'validation_status')}
    acceptance, seal = values['acceptance'], values['review_seal']
    findings = acceptance.get('remaining_P2', [])
    if acceptance.get('schema') != 'independent-h11-formal-audit/v68' \
            or acceptance.get('auditor') != 'carson' or acceptance.get('scope') != str(work) \
            or acceptance.get('lineage_decision') != 'ACCEPTED_LIMITED' \
            or acceptance.get('semantic_quality_decision') != 'QUALITY_HOLD' \
            or acceptance.get('formal_artifact_status') != 'COMPLETED; FAIL/FAIL retained unchanged' \
            or acceptance.get('remaining_P1') != [] or acceptance.get('checks_failed') != [] \
            or [(finding.get('id'), finding.get('priority'), finding.get('blocking_clean_semantic_pair'))
                for finding in findings] != [
                    ('P2-R2-EVENT-INDEX', 2, True), ('P2-R1-SAMPLE-RANGE', 2, False)] \
            or seal.get('schema') != 'independent-h11-final-bindings/v68' \
            or seal.get('semantic_quality_decision') != 'QUALITY_HOLD' \
            or seal.get('all_inputs_unchanged') is not True \
            or seal.get('formal_outputs_modified') is not False \
            or seal.get('remote_calls') != 0 or seal.get('new_captures') != 0:
        raise ValueError('H11 independent review scope/defect mismatch')
    for role, selected in expected.items():
        if role == 'review_seal':
            continue
        binding = (seal.get('artifacts', {}).get(selected.name) if selected.parent == diagnostic
                   else values['input_bindings'].get(str(selected)))
        if not isinstance(binding, dict) or binding.get('sha256') != bound[role][1] \
                or binding.get('bytes') != len(bound[role][0]):
            raise ValueError(f'H11 Carson snapshot binding mismatch: {role}')
    manifest, frozen, batch = (values[name] for name in ('manifest', 'frozen_parent', 'frozen_batch'))
    task = frozen.get('task', {})
    if manifest.get('tasks') != [task] or task.get('id') != key[0] \
            or task.get('checkpoint') != 10 or task.get('parent_ids') != [key[1]] \
            or task.get('entry') != 'index.html' or frozen.get('parent_id') != key[1] \
            or frozen.get('batch') != batch \
            or review_evidence_path(task.get('specification'), 'H11 frozen spec') != expected['selected_spec'] \
            or batch.get('manifest_sha256') != bound['manifest'][1] \
            or batch.get('specifications', {}).get(key[0]) != bound['selected_spec'][1] \
            or batch.get('sources', {}).get(key[0], {}).get('index.html') != bound['selected_source'][1] \
            or manifest.get('policy', {}).get('harness', '').split('+', 1)[-1] != row.get('judge'):
        raise ValueError('H11 frozen identity/material mismatch')
    runtime, plan, result = (values[name] for name in ('selected_runtime', 'selected_plan', 'selected_result'))
    if not isinstance(runtime, list) or len(runtime) != 1 or len(plan.get('scenarios', [])) != 1 \
            or runtime != values['raw_runtime'] or runtime[0] != values['raw_row']:
        raise ValueError('H11 original runtime/capture mismatch')
    groups = [values['selected_request'].get('atomic_cases', [])]
    for scene in (runtime[0], plan['scenarios'][0]):
        if scene.get('id') != scenario:
            raise ValueError('H11 selected scenario mismatch')
        groups.append(scene.get('atomic_checks', []))
    if any([(check.get('criterion_id'), check.get('atom_id'), check.get('case_id'))
            for check in group] != [(key[1], *scope[2:])] for group in groups):
        raise ValueError('H11 selected request/plan/runtime atom scope mismatch')
    status, results = values['validation_status'], result.get('results', [])
    if status.get('status') != 'COMPLETED' or status.get('parent_id') != key[1] \
            or status.get('selected_attempt') != '.' or result.get('execution_status') != 'completed' \
            or result.get('runtime_sha256') != bound['selected_runtime'][1] \
            or result.get('source_sha256', {}).get('index.html') != bound['selected_source'][1] \
            or not frozen.get('specification_sha256') \
            or result.get('spec_sha256') != frozen['specification_sha256'] \
            or len(results) != 1 or results[0].get('criterion_id') != key[1] \
            or results[0].get('scene_status') != 'FAIL' or results[0].get('judgments_completed') is not True \
            or results[0].get('required_case_count') != 1 or results[0].get('completed_case_count') != 1 \
            or results[0].get('missing_case_ids') != []:
        raise ValueError('H11 original result/material mismatch')
    diagnostics = results[0].get('diagnostics', [])
    if len(diagnostics) != 1 or diagnostics[0].get('status') != 'FAIL' \
            or (diagnostics[0].get('atom_id'), diagnostics[0].get('case_id')) != scope[2:] \
            or diagnostics[0].get('repeat_summary', {}).get('verdicts') != ['FAIL', 'FAIL']:
        raise ValueError('H11 original fusion/pair mismatch')
    votes = diagnostics[0].get('repeat_judgments', [])
    if len(votes) != 2 or [vote.get('repeat') for vote in votes] != [1, 2]:
        raise ValueError('H11 original repeat scope mismatch')

    def object_sha(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                        separators=(',', ':'), allow_nan=False).encode()).hexdigest()

    request_hashes, prompt_hashes, wire_hashes = set(), set(), set()
    ledger = {call.get('name'): call for call in values['facts'].get('calls', [])}
    for repeat, vote in enumerate(votes, 1):
        prefix, name = f'r{repeat}', f'judgment-0001-r{repeat}-a2'
        slot, parsed, process, host, prior = (
            json.loads(bound[f'{prefix}_{role}'][0])
            for role in ('slot', 'parsed', 'process', 'host', 'prior_process'))
        scenes = parsed.get('scenarios', [])
        if slot != vote or type(slot.get('repeat')) is not int \
                or (vote.get('atom_id'), vote.get('case_id')) != scope[2:] \
                or vote.get('scenario_id') != scenario or type(vote.get('repeat')) is not int \
                or vote.get('verdict') != 'FAIL' or vote.get('judgment_completed') is not True \
                or vote.get('accepted_attempt') != 2 or vote.get('attempt_limit') != 2 \
                or vote.get('first_attempt') != {'valid': False} \
                or vote.get('judgment') != f'{name}-parsed.json' or vote.get('process') != f'{name}-process.json' \
                or bound[f'{prefix}_parsed'][0] != bound[f'{prefix}_invocation_parsed'][0] \
                or bound[f'{prefix}_process'][0] != bound[f'{prefix}_invocation_process'][0] \
                or parsed.get('valid') is not True or len(scenes) != 1 \
                or scenes[0].get('id') != scenario or len(scenes[0].get('checks', [])) != 1:
            raise ValueError('H11 original slot/parsed binding mismatch')
        check = scenes[0]['checks'][0]
        if (check.get('atom_id'), check.get('case_id')) != scope[2:] or check.get('status') != 'FAIL' \
                or check.get('failure_evidence', {}).get('basis') != 'observed_counterexample' \
                or process.get('invocation_id') != calls[repeat] \
                or process.get('invocation') != f'invocations/{calls[repeat]}' \
                or process.get('name') != name or process.get('status') != 'completed' \
                or process.get('http_status') != 200 or process.get('model') != row['judge'] \
                or process.get('parsed_sha256') != object_sha(parsed) \
                or host.get('invocation_id') != calls[repeat] or host.get('valid') is not True \
                or host.get('parsed_sha256') != object_sha(parsed) or host.get('normalized') != check \
                or host.get('normalized_sha256') != object_sha(check) \
                or prior.get('status') != 'failed' or prior.get('name') != f'judgment-0001-r{repeat}-a1' \
                or bound[f'{prefix}_prior_wire'][0] != b'' \
                or prior.get('response_sha256') != bound[f'{prefix}_prior_wire'][1]:
            raise ValueError('H11 original process/host/prior binding mismatch')
        for field, role in (('request_sha256', 'request'), ('prompt_sha256', 'prompt'),
                            ('response_sha256', 'wire')):
            if process.get(field) != bound[f'{prefix}_{role}'][1]:
                raise ValueError(f'H11 original invocation material mismatch: {field}')
        ticket = ledger.get(name, {})
        if any(ticket.get(field) != process.get(field) for field in (
                'invocation_id', 'status', 'request_sha256', 'prompt_sha256', 'response_sha256')) \
                or ticket.get('http_status') != 200:
            raise ValueError('H11 Carson original call binding mismatch')
        request_hashes.add(process['request_sha256'])
        prompt_hashes.add(process['prompt_sha256'])
        wire_hashes.add(process['response_sha256'])
    if len(request_hashes) != 1 or len(prompt_hashes) != 1 or len(wire_hashes) != 2:
        raise ValueError('H11 retained repeat independence binding mismatch')
    # Only register citation quality; do not rejudge collision geometry or repair either vote.
    return {key: {
        **item, 'evaluation_action': 'HOLD_QUALITY_CERTIFICATION_ONLY', 'hold_sources': [path.name],
        'h11_citation_audit': {
            'blocking_finding': 'P2-R2-EVENT-INDEX', 'qualified_finding': 'P2-R1-SAMPLE-RANGE',
            'semantic_pair_certified': False, 'game_verdict': None, 'automatic_release_allowed': False,
            'hash_binding_limit': 'Agreement with the reviewed snapshot, not historical tamper-proofing.',
        },
    }}


def quality_metrics(current, target):
    quality_registry = read(QUALITY_HOLD_REGISTRY)
    event_registry = read(EVENT_EVIDENCE_HOLD_REGISTRY)
    if event_registry.get('root') != str(ROOT):
        raise ValueError('Event evidence registry root does not match the evaluation root')
    if event_registry.get('policy', {}).get('unknown_votes_listed_as_definite') is not False:
        raise ValueError('Event evidence registry does not explicitly exclude UNKNOWN definite votes')

    quality_holds = {}
    for hold in quality_registry['holds']:
        key = hold['task'], hold['parent']
        if key in quality_holds:
            raise ValueError(f'Duplicate quality hold for {key}')
        if key not in target:
            raise ValueError(f'Quality hold is outside the target scope: {key}')
        if key not in current:
            raise ValueError(f'Quality hold has no current parent record: {key}')
        for path in hold.get('evidence_paths', []):
            checked_evidence_path(path, f'Quality hold evidence for {key}')
        quality_holds[key] = {**hold, 'hold_sources': [QUALITY_HOLD_REGISTRY.name]}

    base_quality_hold_count = len(quality_holds)
    supplemental_holds = reviewed_supplemental_quality_holds(current, target)
    if set(supplemental_holds) & set(quality_holds):
        raise ValueError('Duplicate base and supplemental quality holds')
    quality_holds.update(supplemental_holds)
    coverage_holds = reviewed_coverage_quality_holds(current, target)
    if set(coverage_holds) & set(quality_holds):
        raise ValueError('Duplicate registered and coverage quality holds')
    quality_holds.update(coverage_holds)
    sourceproof_holds = reviewed_sourceproof_quality_holds(current, target)
    if set(sourceproof_holds) & set(quality_holds):
        raise ValueError('Duplicate registered and sourceproof quality holds')
    quality_holds.update(sourceproof_holds)
    h11_holds = reviewed_h11_quality_holds(current, target)
    if set(h11_holds) & set(quality_holds):
        raise ValueError('Duplicate registered and H11 quality holds')
    quality_holds.update(h11_holds)

    event_parents = {}
    for hold in event_registry['definite_parents']:
        key = hold['task'], hold['parent']
        if key in event_parents:
            raise ValueError(f'Duplicate event evidence parent for {key}')
        if key not in target:
            raise ValueError(f'Event evidence hold is outside the target scope: {key}')
        if key not in current:
            raise ValueError(f'Event evidence hold has no current parent record: {key}')
        event_parents[key] = hold
    if len(event_parents) != event_registry['definite_parent_count']:
        raise ValueError('Event evidence definite_parent_count does not match its unique parents')

    atom_cases = {}
    vote_identities = set()
    parent_entry_counts = Counter()
    for hold in event_registry['definite_holds']:
        parent_key = hold['task'], hold['parent']
        if parent_key not in event_parents:
            raise ValueError(f'Event evidence vote has no definite parent registration: {parent_key}')
        if hold.get('classification') != 'definite_hold':
            raise ValueError(f'Non-definite event evidence vote was supplied for {parent_key}')
        if hold.get('verdict') not in {'PASS', 'FAIL'}:
            raise ValueError(f'UNKNOWN or non-decisive event evidence vote for {parent_key}: {hold.get("verdict")}')
        atom_key = *parent_key, hold['atom'], hold['case']
        vote_identity = *atom_key, hold['repeat']
        if vote_identity in vote_identities:
            raise ValueError(f'Duplicate event evidence vote identity: {vote_identity}')
        vote_identities.add(vote_identity)
        parent_entry_counts[parent_key] += 1
        atom_cases.setdefault(atom_key, []).append(hold)

        current_row = current[parent_key]
        selected = current_row.get('selected_attempt', '.')
        selected_work = (Path(current_row['output']) / parent_key[0] / parent_key[1] / selected).resolve()
        if checked_evidence_path(hold['output'], f'Event output for {vote_identity}') != selected_work:
            raise ValueError(f'Event output is not the current selected parent work directory: {vote_identity}')
        for field in ('spec', 'row', 'runtime', 'judgment'):
            checked_evidence_path(hold[field], f'Event {field} for {vote_identity}')

    if {key[:2] for key in atom_cases} != set(event_parents):
        raise ValueError('Event definite parents and definite holds cover different parent sets')
    if len(vote_identities) != event_registry['definite_vote_entry_count']:
        raise ValueError('Event definite_vote_entry_count does not match unique vote entries')
    for key, hold in event_parents.items():
        if parent_entry_counts[key] != hold['definite_vote_entry_count']:
            raise ValueError(f'Event parent vote count mismatch for {key}')

    contract_review = rubric_contract_review_metrics(atom_cases)
    final_review = final_review_overlay(atom_cases, contract_review)
    flagged_atoms = []
    for key in sorted(atom_cases):
        task, parent, atom, case = key
        entries = sorted(atom_cases[key], key=lambda row: row['repeat'])
        repeats = [row['repeat'] for row in entries]
        verdicts = [row['verdict'] for row in entries]
        if repeats != [1, 2] or len(set(verdicts)) != 1:
            raise ValueError(f'Event hold is not a two-repeat decisive pair for {key}: {list(zip(repeats, verdicts))}')
        if len({row.get('event_requirement') for row in entries}) != 1:
            raise ValueError(f'Event requirement differs between repeats for {key}')
        if len({row.get('scenario') for row in entries}) != 1:
            raise ValueError(f'Event scenario differs between repeats for {key}')
        evidence_paths = list(dict.fromkeys(
            row[field] for row in entries for field in ('output', 'spec', 'row', 'runtime', 'judgment')
        ))
        review_path, review = contract_review['reviews'][key]
        flagged_atoms.append({
            'task': task, 'parent': parent, 'atom': atom, 'case': case,
            'scenario': entries[0].get('scenario'), 'repeats': repeats, 'verdicts': verdicts,
            'event_requirement': entries[0]['event_requirement'], 'evidence_paths': evidence_paths,
            'issue_type': 'native_event_evidence_contract_violation',
            'rubric_action': 'REVIEW_EVENT_MODALITY_CONTRACT',
            'evaluation_action': 'HOLD_DECISIVE_RESULT',
            'contract_review': review['recommended_action'],
            'confidence': review['confidence'],
            'reason': review['reason'],
            'source_evidence': review['source_evidence'],
            'recommended_action': review['recommended_action'],
            'contract_review_registry': str(review_path),
        })

    remaining_event_parents = {key[:2] for key in final_review['remaining_keys']}
    released_event_parents = set(event_parents) - remaining_event_parents
    released_counts = Counter(key[:2] for key in final_review['release_keys'])
    remaining_counts = Counter(key[:2] for key in final_review['remaining_keys'])
    registries_by_parent = {}
    for key, review in final_review['reviews'].items():
        registries_by_parent.setdefault(key[:2], set()).add(review['registry'])

    all_holds = {key: dict(hold) for key, hold in quality_holds.items()}
    for key, event_hold in event_parents.items():
        event_fields = {
            'event_definite_vote_entry_count': event_hold['definite_vote_entry_count'],
            'event_evidence_hold': True,
            'event_hold_active_after_review': key in remaining_event_parents,
            'event_overlay_released_atom_count': released_counts[key],
            'event_overlay_remaining_atom_count': remaining_counts[key],
            'event_overlay_registries': sorted(registries_by_parent.get(key, set())),
        }
        if key in all_holds:
            all_holds[key] = {**all_holds[key], **event_fields,
                              'hold_sources': [*all_holds[key]['hold_sources'], EVENT_EVIDENCE_HOLD_REGISTRY.name]}
        else:
            all_holds[key] = {
                **event_hold, **event_fields,
                'issue_type': 'native_event_evidence_contract_violation',
                'rubric_action': 'REVIEW_EVENT_MODALITY_CONTRACT',
                'evaluation_action': 'HOLD_DECISIVE_RESULT',
                'hold_sources': [EVENT_EVIDENCE_HOLD_REGISTRY.name],
            }

    holds = {key: row for key, row in all_holds.items()
             if key in quality_holds or key in remaining_event_parents}
    hold_parents = [{**all_holds[key], 'status': current[key]['status'], 'judge': current[key]['judge'],
                     'output': current[key]['output'],
                     'active_after_review': key in holds,
                     'event_overlay_released_parent': key in released_event_parents,
                     'event_overlay_released_atom_count': released_counts[key],
                     'event_overlay_remaining_atom_count': remaining_counts[key]}
                    for key in sorted(all_holds)]
    certified_completed = {key: row for key, row in current.items()
                           if row['status'] == 'COMPLETED' and key not in holds}
    certified_by_judge = Counter(row['judge'] for row in certified_completed.values())
    task_parents = {}
    for task, parent in target:
        task_parents.setdefault(task, set()).add((task, parent))
    strict_raw_tasks = {
        task for task, parents in task_parents.items()
        if all(current.get(key, {}).get('status') in {'COMPLETED', 'SKIPPED_SATURATED'}
               for key in parents)
    }
    strict_quality_certified_tasks = {
        task for task in strict_raw_tasks
        if not any(key in holds for key in task_parents[task])
    }
    flagged_atoms_after_review = [
        atom for atom in flagged_atoms
        if (atom['task'], atom['parent'], atom['atom'], atom['case']) in final_review['remaining_keys']]
    overlap = set(quality_holds) & set(event_parents)
    return {
        'quality_hold_parent_count': len(all_holds),
        'quality_hold_parent_count_after_review': len(holds),
        'quality_hold_registry_parent_count': base_quality_hold_count,
        'supplemental_quality_hold_parent_count': len(supplemental_holds),
        'coverage_quality_hold_parent_count': len(coverage_holds),
        'sourceproof_quality_hold_parent_count': len(sourceproof_holds),
        'h11_quality_hold_parent_count': len(h11_holds),
        'quality_hold_registered_parent_count': len(quality_holds),
        'quality_hold_registry_parent_counts': {
            str(QUALITY_HOLD_REGISTRY): base_quality_hold_count,
            str(SUPPLEMENTAL_QUALITY_HOLD_REGISTRY): len(supplemental_holds),
            **({str(REVIEWED_COVERAGE_HOLD_REGISTRY): len(coverage_holds)} if coverage_holds else {}),
            **({str(REVIEWED_SOURCEPROOF_HOLD_REGISTRY): len(sourceproof_holds)} if sourceproof_holds else {}),
            **({str(REVIEWED_H11_HOLD_REGISTRY): len(h11_holds)} if h11_holds else {}),
        },
        'quality_hold_overlap_parent_count': len(overlap),
        'quality_hold_overlap_parents': [{'task': task, 'parent': parent} for task, parent in sorted(overlap)],
        'quality_hold_parents': hold_parents,
        'quality_hold_registries': [
            str(QUALITY_HOLD_REGISTRY), str(EVENT_EVIDENCE_HOLD_REGISTRY),
            str(SUPPLEMENTAL_QUALITY_HOLD_REGISTRY),
            *([str(REVIEWED_COVERAGE_HOLD_REGISTRY)] if coverage_holds else []),
            *([str(REVIEWED_SOURCEPROOF_HOLD_REGISTRY)] if sourceproof_holds else []),
            *([str(REVIEWED_H11_HOLD_REGISTRY)] if h11_holds else [])],
        'h11_quality_hold_registry': str(REVIEWED_H11_HOLD_REGISTRY) if h11_holds else None,
        'event_evidence_hold_parent_count': len(event_parents),
        'event_hold_parent_count_after_review': len(remaining_event_parents),
        'event_released_parent_count': len(released_event_parents),
        'event_released_parents': [
            {'task': task, 'parent': parent, 'released_atom_count': released_counts[task, parent]}
            for task, parent in sorted(released_event_parents)],
        'event_evidence_hold_vote_entry_count': len(vote_identities),
        'flagged_rubric_atom_case_count': len(flagged_atoms),
        'flagged_rubric_atom_case_count_after_review': len(flagged_atoms_after_review),
        'flagged_rubric_atoms': flagged_atoms,
        'flagged_rubric_atoms_after_review': flagged_atoms_after_review,
        'rubric_contract_review_registries': contract_review['registries'],
        'rubric_contract_review_coverage': contract_review['coverage'],
        'rubric_contract_review_counts': contract_review['counts'],
        'rubric_contract_review_atoms': contract_review['atom_lists'],
        'rubric_contract_review_parents': contract_review['parent_lists'],
        'final_review_registries': final_review['registries'],
        'final_review_coverage': final_review['coverage'],
        'final_review_group_counts': final_review['group_counts'],
        'event_release_actions': final_review['release_actions'],
        'event_released_atom_cases': final_review['released_atom_cases'],
        'event_retained_reviewed_atom_cases': final_review['retained_reviewed_atom_cases'],
        'quality_held_completed_parent_count': sum(current[key]['status'] == 'COMPLETED' for key in all_holds),
        'quality_held_completed_parent_count_after_review': sum(
            current[key]['status'] == 'COMPLETED' for key in holds),
        'quality_certified_completed_parent_count': len(certified_completed),
        'quality_certified_completed_by_judge': dict(certified_by_judge),
        'strict_raw': len(strict_raw_tasks),
        'strict_raw_tasks': sorted(strict_raw_tasks),
        'strict_quality_certified': len(strict_quality_certified_tasks),
        'strict_quality_certified_tasks': sorted(strict_quality_certified_tasks),
    }


def pair_metrics(current):
    pairs = agreeing = decisive = completed_slots = 0
    issues = []
    for (task, parent), row in current.items():
        if row['status'] not in {'COMPLETED', 'NEEDS_RETRY', 'NEEDS_ATTENTION'}:
            continue
        completed_slots += row.get('completed_slots', 0)
        if row['status'] != 'COMPLETED':
            continue
        selected = row.get('selected_attempt', '.')
        work = Path(row['output']) / task / parent / selected
        votes = {}
        for path in _evidence_glob(work / 'slots', '*.json'):
            slot = read(path)
            if slot.get('judgment_completed') is not True:
                continue
            votes.setdefault((slot.get('atom_id'), slot.get('case_id')), {})[slot.get('repeat')] = slot.get('verdict')
        for key, repeats in votes.items():
            if set(repeats) != {1, 2}:
                issues.append(f'{task}/{parent}/{key}: repeats={sorted(repeats)}')
                continue
            pairs += 1
            same = repeats[1] == repeats[2]
            agreeing += same
            decisive += same and repeats[1] in {'PASS', 'FAIL'}
    return {'pairs': pairs, 'agreeing_pairs': agreeing, 'decisive_agreeing_pairs': decisive,
            'agreement_rate': agreeing / pairs if pairs else None,
            'decisive_agreement_rate': decisive / pairs if pairs else None,
            'completed_slots': completed_slots, 'issues': issues}


def fresh_manifest_scope(manifest_path, rows, target):
    manifest = read(manifest_path)
    scope_list = [(task['id'], parent) for task in manifest['tasks'] for parent in task['parent_ids']]
    scope = set(scope_list)
    if len(scope) != len(scope_list):
        raise ValueError(f'Duplicate parent in fresh manifest: {manifest_path}')
    unexpected = set(rows) - scope
    if unexpected:
        raise ValueError(f'Fresh output published parents outside its manifest scope: {sorted(unexpected)}')
    outside_target = scope - target
    if outside_target:
        raise ValueError(f'Fresh manifest is outside the target scope: {sorted(outside_target)}')
    return scope


def fresh_priority_provenance(scope):
    manifest_path = next(iter(MINIMAX_FRESH_PRIORITY_OUTPUTS.values()))
    audit = read(MINIMAX_FRESH_PRIORITY_SOURCE_AUDIT)
    if audit.get('manifest') != str(manifest_path):
        raise ValueError('Fresh v21 source audit refers to a different manifest')
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    if audit.get('manifest_sha256') != digest:
        raise ValueError('Fresh v21 manifest hash does not match its source audit')
    provenance = {}
    allowed_sources = {
        'output-minimax-step-recovery-pool-1-v11b',
        'manifest-minimax-fresh-pool-2-v15b.json',
    }
    for row in audit['parent_provenance']:
        key = row['task'], row['parent_id']
        if key in provenance:
            raise ValueError(f'Duplicate fresh v21 source provenance for {key}')
        if row.get('candidate_source') not in allowed_sources:
            raise ValueError(f'Fresh v21 source is not v11b/v15 for {key}: {row.get("candidate_source")}')
        if row.get('valid_vote_count') != 0:
            raise ValueError(f'Fresh v21 source audit contains valid votes for {key}')
        provenance[key] = row
    if set(provenance) != scope or audit.get('totals', {}).get('parents') != len(scope):
        raise ValueError('Fresh v21 source provenance and manifest scope differ')
    return provenance


def step_zero_vote_manifest_scope(manifest_path, rows, target):
    scope = fresh_manifest_scope(manifest_path, rows, target)
    manifest = read(manifest_path)
    if manifest['policy']['harness'].split('+', 1)[-1] != 'step-5-preview':
        raise ValueError(f'Step zero-vote priority manifest has the wrong judge: {manifest_path}')
    if manifest.get('replaces_previous_results') is not False:
        raise ValueError(f'Step zero-vote priority output must be fresh: {manifest_path}')
    recovery_keys = [key for key in manifest if key.startswith('v') and key.endswith('_recovery')]
    if len(recovery_keys) != 1:
        raise ValueError(f'Step priority must declare exactly one versioned recovery: {manifest_path}')
    recovery_key = recovery_keys[0]
    recovery = manifest[recovery_key]
    if recovery.get('judge_model') != 'step-5-preview' or recovery.get('other_judge_models_allowed') is not False:
        raise ValueError(f'Step zero-vote priority recovery is not Step-only: {manifest_path}')
    fresh_review, fresh_capture = recovery.get('fresh_review'), recovery.get('fresh_capture')
    if not isinstance(fresh_review, bool) or not isinstance(fresh_capture, bool):
        raise ValueError(f'Step recovery must declare fresh_review/fresh_capture booleans: {manifest_path}')
    if fresh_review and recovery.get('review_reuse', False) is not False:
        raise ValueError(f'Step fresh review cannot reuse an old review: {manifest_path}')
    if fresh_capture and recovery.get('capture_reuse', False) is not False:
        raise ValueError(f'Step fresh capture cannot reuse an old capture: {manifest_path}')
    if (not fresh_review or not fresh_capture) \
            and recovery.get('preserve_acquisition_review_and_capture') is not True:
        raise ValueError(f'Step non-fresh recovery must preserve acquisition/review/capture: {manifest_path}')
    if recovery.get('full_parent_double_judgment') is not True:
        raise ValueError(f'Step zero-vote priority recovery is not a full-parent takeover: {manifest_path}')
    if recovery.get('valid_vote_parents_in_scope') != 0 or recovery.get('valid_votes_in_scope') != 0:
        raise ValueError(f'Step zero-vote priority manifest contains old valid votes: {manifest_path}')
    if recovery.get('included_parents') != len(scope):
        raise ValueError(f'Step zero-vote priority parent count differs from its scope: {manifest_path}')
    for field in ('migrate_step_judgments', 'migrate_minimax_judgments',
                  'migrate_failed_call_budgets', 'migrate_v26_review_or_capture'):
        if recovery.get(field, False) is not False:
            raise ValueError(f'Step zero-vote priority output reuses old artifacts: {manifest_path}/{field}')
    reuse_acquisition = recovery.get('reuse_acquisition')
    if not isinstance(reuse_acquisition, bool):
        raise ValueError(f'Step recovery must declare reuse_acquisition: {manifest_path}')
    if reuse_acquisition:
        if not isinstance(recovery.get('reuse_from'), str) or not recovery['reuse_from']:
            raise ValueError(f'Step reuse recovery must declare reuse_from: {manifest_path}')
        if recovery.get('preserve_acquisition_review_and_capture') is not True \
                or recovery.get('fresh_acquisition', False) is not False:
            raise ValueError(f'Step reuse recovery has inconsistent acquisition policy: {manifest_path}')
    elif recovery.get('reuse_from') is not None:
        raise ValueError(f'Step fresh recovery declares review/capture reuse: {manifest_path}')
    prebuilt = recovery.get('prebuilt_candidates')
    if prebuilt is None:
        if fresh_review or fresh_capture or recovery.get('prebuilt_resample_required', False) is not False:
            raise ValueError(f'Step recovery has an invalid null prebuilt registry: {manifest_path}')
    else:
        if not isinstance(prebuilt, str) or not prebuilt:
            raise ValueError(f'Step priority must declare its prebuilt candidate registry: {manifest_path}')
        prebuilt_path = Path(prebuilt) if Path(prebuilt).is_absolute() else ROOT / prebuilt
        if not prebuilt_path.is_file():
            raise ValueError(f'Step prebuilt candidate registry does not exist: {prebuilt}')
    tasks = {
        (task['id'], parent): {
            **task, 'reasoning_effort': manifest['policy'].get('reasoning_effort'),
            'recovery_version': recovery_key.removesuffix('_recovery'),
            'fresh_review': fresh_review, 'fresh_capture': fresh_capture,
            'reuse_acquisition': reuse_acquisition, 'reuse_from': recovery.get('reuse_from'),
            'prebuilt_candidates': prebuilt,
            'expected_double_judgment_slots': recovery.get('expected_double_judgment_slots'),
        }
        for task in manifest['tasks'] for parent in task['parent_ids']
    }
    return scope, tasks


def apply_step_zero_vote_priority(step_rows, scope, tasks, current, v21_scope, minimax_v21,
                                  older_groups, t095, allowed_step_vote_history=None):
    allowed_step_vote_history = allowed_step_vote_history or {}
    unexpected = set(step_rows) - scope
    if unexpected:
        raise ValueError(f'Step zero-vote priority published out-of-scope parents: {sorted(unexpected)}')
    for key, row in step_rows.items():
        if row['judge'] != 'step-5-preview':
            raise ValueError(f'Step zero-vote priority would mix judges for {key}: {row["judge"]}')
    require_disjoint(scope, t095, 'Latest Step zero-vote scope', 'T095 formal Step')

    takeover_audit = {}
    for key in sorted(scope):
        if key not in current:
            raise ValueError(f'Step zero-vote priority has no previous parent record: {key}')
        previous = current[key]
        if previous['judge'] != 'MiniMax-M3.1-Flash' or previous['status'] != 'ERROR':
            raise ValueError(f'Step zero-vote priority must replace current MiniMax ERROR: {key}')
        previous_votes = valid_vote_count(key, previous)
        if previous_votes:
            raise ValueError(f'Step zero-vote priority current parent has valid votes: {key}/{previous_votes}')
        task = tasks[key]
        for field in ('source', 'specification'):
            if previous.get(field) != task[field]:
                raise ValueError(f'Step zero-vote priority {field} mismatch for {key}')
        if key in v21_scope:
            v21_row = minimax_v21.get(key)
            if v21_row is None or v21_row['status'] != 'ERROR':
                raise ValueError(f'Step zero-vote priority overlaps an in-flight v21 parent: {key}')

        verified_sources = []
        for name, group in older_groups:
            if key not in group:
                continue
            older = group[key]
            votes = valid_vote_count(key, older)
            allowed_history = (
                name == 'Step v8' and older['status'] != 'COMPLETED'
                and votes > 0 and allowed_step_vote_history.get(key) == votes)
            if (older['status'] == 'COMPLETED' or votes) and not allowed_history:
                raise ValueError(
                    f'Step zero-vote priority would overwrite {name} history for {key}: '
                    f'status={older["status"]}, valid_votes={votes}')
            if name.startswith('MiniMax') and (older['judge'] != 'MiniMax-M3.1-Flash'
                                               or older['status'] != 'ERROR'):
                raise ValueError(f'Step zero-vote priority found non-ERROR MiniMax history for {key}: {name}')
            if name in {'Step v8', 'MiniMax judgment priority'} and older['status'] != 'ERROR' \
                    and not allowed_history:
                raise ValueError(f'Step zero-vote priority overlaps active {name} for {key}')
            verified_sources.append({'layer': name, 'output': older['output'],
                                     'status': older['status'], 'valid_votes': votes,
                                     'votes_not_reused': allowed_history})
        takeover_audit[f'{key[0]}/{key[1]}'] = {
            'source': task['source'], 'specification': task['specification'],
            'judge': 'step-5-preview', 'reasoning_effort': task['reasoning_effort'],
            'recovery_version': task['recovery_version'],
            'prebuilt_candidates': task['prebuilt_candidates'],
            'fresh_review': task['fresh_review'], 'fresh_capture': task['fresh_capture'],
            'reuse_acquisition': task['reuse_acquisition'], 'reuse_from': task['reuse_from'],
            'previous_output': previous['output'], 'previous_status': previous['status'],
            'previous_valid_votes': previous_votes, 'v21_in_flight_overlap': False,
            'historical_step_votes_not_reused': allowed_step_vote_history.get(key, 0),
            'verified_zero_vote_sources': verified_sources,
        }

    selected = {key: row for key, row in step_rows.items() if row['status'] == 'COMPLETED'}
    for key, row in selected.items():
        votes = valid_vote_count(key, row)
        expected = tasks[key]['expected_double_judgment_slots']
        if not votes or row.get('completed_slots') != votes:
            raise ValueError(f'Prebuilt Step latest COMPLETED parent lacks complete fresh judgments: {key}')
        if expected is not None and votes != expected:
            raise ValueError(f'Step latest judgment slot count differs from its manifest for {key}: '
                             f'{votes} != {expected}')
        judgment = pair_metrics({key: row})
        if judgment['issues'] or judgment['pairs'] * 2 != votes:
            raise ValueError(f'Step latest COMPLETED parent does not have complete judgment pairs: {key}')
        takeover_audit[f'{key[0]}/{key[1]}'].update({
            'selected_output': row['output'], 'selected_valid_votes': votes,
            'selected_judgment_pairs': judgment['pairs'],
        })
    current.update(selected)
    return selected, takeover_audit


def validate_continuation_condition(invocation, process, policy):
    """Read generation settings from the original request, not a saved summary."""
    def require(condition, message):
        if not condition:
            raise ValueError(f'Continuation call condition/generation mismatch: {message}')

    require(process.get('schema') == 'judge-invocation/v1'
            and process.get('status') == 'completed'
            and process == read(invocation / 'process.json')
            and process.get('invocation_id') == invocation.name, 'native process identity')
    raw = _read_bytes(invocation / 'request.json')
    require(hashlib.sha256(raw).hexdigest() == process.get('request_sha256'), 'request hash')
    payload = json.loads(raw)
    require(isinstance(payload, dict) and payload.get('model') == process.get('model'),
            'request model')
    require(payload.get('temperature') == process.get('temperature')
            and payload.get('max_tokens') == process.get('max_output_tokens'),
            'request generation settings')
    parameters = {field: value for field, value in payload.items()
                  if field not in {'model', 'system', 'messages', 'metadata', 'user'}}
    if 'request_parameters' in process:
        summary = process['request_parameters']
        require(summary.get('complete_request') is True and summary.get('sent') == parameters,
                'saved generation summary differs from actual request')
    protocol = process.get('api_protocol', 'openai')
    require(protocol in {'openai', 'anthropic'}
            and ('api_protocol' not in policy or protocol == policy['api_protocol']),
            'API protocol')
    endpoint = process.get('endpoint_sha256')
    require(isinstance(endpoint, str) and len(endpoint) == 64
            and ('base_url' not in policy
                 or endpoint == hashlib.sha256(policy['base_url'].encode()).hexdigest()), 'endpoint')
    require('temperature' not in policy or (
        'temperature' in payload and payload['temperature'] == policy['temperature']),
        'manifest temperature differs from actual request')
    return json.dumps({'model': payload['model'], 'protocol': protocol, 'endpoint': endpoint,
                       'generation': parameters}, sort_keys=True, separators=(',', ':'), allow_nan=False)


def validate_continuation_wire(invocation, process):
    """Reparse retained provider bytes with the hash-pinned frozen host parser."""
    def require(condition, message):
        if not condition:
            raise ValueError(f'Continuation provider/parser mismatch: {message}')

    raw = _read_bytes(invocation / 'response-wire.bin')
    require(hashlib.sha256(raw).hexdigest() == process.get('response_sha256'), 'wire hash')
    provider = json.loads(raw)
    require(isinstance(provider, dict) and provider == read(invocation / 'api-response.json'),
            'API envelope')
    require(provider.get('model') == process.get('actual_model') == process.get('model')
            and provider.get('usage') == process.get('usage'), 'model/usage')
    protocol = process.get('api_protocol', 'openai')
    require(protocol in {'openai', 'anthropic'}, 'unsupported API protocol')
    if protocol == 'anthropic':
        require(provider.get('type') == 'message' and provider.get('role') == 'assistant'
                and provider.get('stop_reason') != 'max_tokens', 'Anthropic envelope/truncation')
        blocks = provider.get('content')
        require(isinstance(blocks, list) and all(
            isinstance(block, dict) and block.get('type') in {'text', 'thinking', 'redacted_thinking'}
            and (block['type'] != 'text' or isinstance(block.get('text'), str))
            for block in blocks), 'Anthropic content blocks')
        answer = ''.join(block['text'] for block in blocks if block['type'] == 'text')
    else:
        choices = provider.get('choices')
        require(isinstance(choices, list) and bool(choices) and isinstance(choices[0], dict)
                and isinstance(choices[0].get('message'), dict)
                and choices[0].get('finish_reason') != 'length', 'OpenAI envelope/truncation')
        answer = choices[0]['message'].get('content')
    require(isinstance(answer, str) and bool(answer.strip()), 'empty answer')
    answer_bytes = answer.encode()
    require(hashlib.sha256(answer_bytes).hexdigest() == process.get('answer_sha256')
            and answer_bytes == _read_bytes(invocation / 'raw-response.txt'), 'answer file/hash')
    parser_source = _read_pinned_continuation_parser()
    parser = {}
    # Execute only this pinned, stdlib-only parser; do not import an actor or write its pycache.
    exec(compile(parser_source, str(CONTINUATION_JSON_PARSER), 'exec'), parser)
    parsed, _ = parser['parse_model_object'](answer)
    require(parsed == read(invocation / 'parsed.json'), 'parsed differs from provider answer')
    response_id = provider.get('id')
    require(response_id is None or (isinstance(response_id, str) and bool(response_id)),
            'invalid provider response identity')
    return parsed, response_id


def validate_continuation_group(selected, plan, records, policy, key):
    """Allow shared calls only through the runner's bound scene-batch receipts."""
    def require(condition, message):
        if not condition:
            raise ValueError(f'Continuation grouped vote {message}: {key}')

    def object_sha(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                         separators=(',', ':'), allow_nan=False).encode()).hexdigest()

    def local_file(relative, directory=None):
        require(isinstance(relative, str) and bool(relative), 'has no evidence path')
        path = _resolve_evidence(selected / relative)
        require(not Path(relative).is_absolute() and path.is_relative_to(selected)
                and (directory is None or path.parent == selected / directory),
                'evidence path escapes its scope')
        return path

    require(policy.get('judgment_grouping') == 'scene', 'requires opt-in scene grouping')
    relatives = {slot.get('batch_attempt') for _, slot, _, _ in records}
    require(len(relatives) == 1 and None not in relatives, 'lacks one actual batch receipt')
    batch_path = local_file(next(iter(relatives)), 'judgment-batches')
    batch = read(batch_path)
    name = 'judgment-' + batch_path.stem
    require(batch.get('schema') == 'atomic-judge-batch/v1' and batch.get('name') == name,
            'batch identity changed')
    sequence = batch_path.stem.rsplit('-a', 1)
    require(len(sequence) == 2 and sequence[0] == batch.get('group_id')
            and sequence[1].isdigit() and int(sequence[1]) > 0, 'batch/group name changed')
    groups = read(local_file('judgment-groups.json'))
    require(groups.get('schema') == 'atomic-judge-groups/v1'
            and groups.get('inputs') == batch.get('inputs'), 'group/input identity changed')
    for filename in ('request.json', 'plan.json', 'runtime.json', 'review.json', 'interventions.json'):
        require(batch.get('inputs', {}).get(filename) == hashlib.sha256(
            _read_bytes(local_file(filename))).hexdigest(), f'input changed: {filename}')
    expected = {
        f'{index:04d}-r{repeat}.json': (scene.get('id'), check['atom_id'], check['case_id'], repeat)
        for index, (scene, check) in enumerate(
            ((scene, check) for scene in plan['scenarios'] for check in scene['atomic_checks']), 1)
        for repeat in (1, 2)}
    require(all(scene.get('criterion_id') == key[1]
                and all((check.get('criterion_id') or scene['criterion_id']) == key[1]
                        for check in scene['atomic_checks']) for scene in plan['scenarios']),
            'crosses parent scope')
    group_rows = groups.get('groups', [])
    listed = [slot for group in group_rows for slot in group.get('slots', [])]
    require(len(listed) == len(set(listed)) and set(listed) == set(expected),
            'group slot coverage changed')
    max_cases = policy.get('judgment_group_max_cases', 4)
    max_chars = policy.get('judgment_group_max_prompt_chars', 950_000)
    require(type(max_cases) is int and max_cases > 0 and groups.get('max_cases') == max_cases
            and type(max_chars) is int and 1 <= max_chars <= 950_000
            and groups.get('max_prompt_chars') == max_chars,
            'group limits changed')
    require(len({group.get('id') for group in group_rows}) == len(group_rows),
            'duplicate group identity')
    for group in group_rows:
        members = group.get('slots', [])
        require(0 < len(members) <= max_cases
                and len({(expected[member][0], expected[member][3]) for member in members}) == 1,
                'crosses scenarios or independent repeats')
    matching = [group for group in group_rows if group.get('id') == batch.get('group_id')]
    require(len(matching) == 1, 'has no unique declared group')
    members = batch.get('members', [])
    member_names = [member.get('slot') for member in members]
    require(bool(members) and len(member_names) == len(set(member_names))
            and set(member_names) <= set(matching[0]['slots']), 'batch membership changed')
    by_slot = {member['slot']: member for member in members}
    for member in members:
        require(tuple(member.get(field) for field in ('scenario_id', 'atom_id', 'case_id', 'repeat'))
                == expected[member['slot']] and type(member.get('repeat')) is int
                and type(member.get('attempt')) is int and type(member.get('attempt_limit')) is int
                and 1 <= member['attempt'] <= member['attempt_limit'], 'member scope/budget changed')
    process, host = records[0][2:]
    call_id = process.get('invocation_id')
    require(isinstance(call_id, str) and call_id not in {'', '.', '..'}
            and Path(call_id).name == call_id
            and process.get('invocation') == f'invocations/{call_id}', 'invocation identity changed')
    invocation = local_file(process['invocation'], 'invocations')
    require(process == read(local_file(f'invocations/{call_id}/process.json'))
            and process.get('schema') == 'judge-invocation/v1' and process.get('name') == name
            and process.get('max_output_tokens') == batch.get('max_output_tokens')
            and process.get('prompt_sha256') == batch.get('prompt_sha256'),
            'native process/reservation changed')
    for field, filename in (('request_sha256', 'request.json'), ('prompt_sha256', 'prompt.txt'),
                            ('response_sha256', 'response-wire.bin')):
        require(process.get(field) == hashlib.sha256(_read_bytes(local_file(
            f'invocations/{call_id}/{filename}'))).hexdigest(),
                f'native invocation material changed: {filename}')
    parsed, response_id = validate_continuation_wire(invocation, process)
    normalized = host.get('normalized', {})
    require(parsed == read(local_file(f'{name}-parsed.json')) and parsed.get('valid') is True
            and process.get('parsed_sha256') == object_sha(parsed)
            and host.get('schema') == 'judge-host-validation/v1'
            and host.get('invocation_id') == call_id
            and host.get('parsed_sha256') == object_sha(parsed)
            and isinstance(normalized, dict)
            and host.get('normalized_sha256') == object_sha(normalized)
            and normalized.get('schema') == 'atomic-judge-batch-validation/v1'
            and type(host.get('valid')) is bool and normalized.get('valid') is host['valid'],
            'native parsed/host binding changed')
    case_keys = [(member['scenario_id'], member['atom_id'], member['case_id']) for member in members]
    require(normalized.get('case_keys') == [list(case) for case in case_keys],
            'host validation scope changed')
    accepted = normalized.get('accepted', [])
    accepted_keys = [(check.get('scenario_id'), check.get('atom_id'), check.get('case_id'))
                     for check in accepted]
    require(len(accepted_keys) == len(set(accepted_keys)) and set(accepted_keys) <= set(case_keys)
            and {tuple(case) for case in normalized.get('missing', [])} == set(case_keys) - set(accepted_keys)
            and (not host['valid'] or (not normalized.get('errors') and not normalized.get('missing'))),
            'host accepted/missing membership changed')
    raw_checks = [(scene.get('id'), check) for scene in parsed.get('scenarios', [])
                  for check in scene.get('checks', [])]
    require(all((sid, check.get('atom_id'), check.get('case_id')) in case_keys
                for sid, check in raw_checks), 'raw response contains out-of-scope checks')
    for slot_name, slot, alias, validation in records:
        require(slot_name in by_slot and alias == process and validation == host
                and slot.get('process') == f'{name}-process.json'
                and slot.get('judgment') == f'{name}-parsed.json',
                'slot/alias does not belong to the invocation')
        member = by_slot[slot_name]
        require(tuple(slot.get(field) for field in ('scenario_id', 'atom_id', 'case_id', 'repeat'))
                == expected[slot_name] and type(slot.get('repeat')) is int
                and member['attempt'] == slot.get('accepted_attempt')
                and member['attempt_limit'] <= slot.get('attempt_limit', 0),
                'selected member scope/attempt changed')
        case = expected[slot_name][:3]
        checks = [check for sid, check in raw_checks
                  if (sid, check.get('atom_id'), check.get('case_id')) == case]
        accepted_check = [check for check in accepted
                          if (check.get('scenario_id'), check.get('atom_id'), check.get('case_id')) == case]
        require(len(checks) == len(accepted_check) == 1
                and accepted_check[0] == {**checks[0], 'scenario_id': case[0]}
                and checks[0].get('status') == slot.get('verdict'),
                'case lacks its own accepted original check')
    return response_id


def apply_continuation_outputs(current, target, statuses, mappings=None,
                               defensive=False, statuses_sink=None, deferred_errors=None):
    """Publish only complete whole-parent recoveries; retain failures as diagnostics.

    v2: mappings defaults to the plan continuation layer. defensive=True is
    used for auto-discovered new batches, so a malformed new batch is recorded
    per batch instead of aborting the whole final report.
    """
    sink = statuses if statuses_sink is None else statuses_sink
    attempts = []
    selected_mappings = mappings if mappings is not None else CONTINUATION_OUTPUTS
    for output, manifest_path in selected_mappings.items():
        if defensive:
            try:
                attempts.extend(_apply_continuation_batch(
                    current, target, sink, output, manifest_path, validate_all=True))
            except PublicationEvidenceChanged:
                raise
            except INVALID_BATCH as error:
                if deferred_errors is not None:
                    deferred_errors.append({'output': output_label(output), 'error': str(error)})
                sink[output_label(output)] = {
                    'status': 'AUDIT_DEFERRED', 'finished_at': None,
                    'stop_reason': f'validation deferred: {error}',
                }
            continue
        if (output / 'progress.json').is_file():
            attempts.extend(_apply_continuation_batch(current, target, sink, output, manifest_path))
    return attempts


def _apply_continuation_batch(current, target, statuses, output, manifest_path, *, validate_all=False):
    manifest = read(manifest_path)
    rows, progress = collect(output, manifest_path)
    scope = {(task['id'], parent) for task in manifest['tasks'] for parent in task['parent_ids']}
    if not scope <= target or not set(rows) <= scope:
        raise ValueError(f'Continuation contains out-of-scope parents: {output}')
    frozen = read(output / 'frozen-batch.json')
    if frozen['manifest_sha256'] != hashlib.sha256(_read_bytes(manifest_path)).hexdigest():
        raise ValueError(f'Continuation manifest changed: {output}')
    require_complete_double_judgment(rows, f'Continuation {output_label(output)}')
    attempts = []
    replacements = {}
    seen_provider_responses = set()
    for key, row in sorted(rows.items()):
        previous = current.get(key)
        item = {'task': key[0], 'parent': key[1], 'output': str(output),
                'status': row['status'], 'judge': row['judge'],
                'valid_votes': valid_vote_count(key, row),
                'error': row.get('error'), 'selected': False}
        attempts.append(item)
        if previous is None:
            item['no_previous_parent'] = True
        else:
            for field in ('source', 'specification'):
                if previous.get(field) != row.get(field):
                    raise ValueError(f'Continuation {field} changed: {key}')
        if row['status'] != 'COMPLETED':
            continue
        if previous is not None and previous['status'] == 'COMPLETED':
            item['preserved_completed_output'] = previous['output']
        replace = previous is not None and previous['status'] != 'COMPLETED'
        if not (replace or validate_all):
            continue
        if replace:
            if previous['judge'] != row['judge'] and valid_vote_count(key, previous):
                raise ValueError(f'Continuation would replace another judge with valid votes: {key}')
            old_frozen = read(Path(previous['output']) / 'frozen-batch.json')
            for field in ('sources', 'specifications'):
                if frozen[field][key[0]] != old_frozen[field][key[0]]:
                    raise ValueError(f'Continuation frozen {field} changed: {key}')
        parent_work = Path(row['output']) / key[0] / key[1]
        binding = read(parent_work / 'frozen-parent.json')
        manifest_task = next(task for task in manifest['tasks'] if task['id'] == key[0])
        if binding.get('batch') != frozen or binding.get('task') != manifest_task \
                or binding.get('parent_id') != key[1]:
            raise ValueError(f'Continuation parent is not bound to this batch: {key}')
        selected = _resolve_evidence(parent_work / row.get('selected_attempt', '.'))
        if not selected.is_relative_to(parent_work.resolve()):
            raise ValueError(f'Continuation selected attempt escapes its parent: {key}')
        plan = read(selected / 'plan.json')
        expected = {(check['atom_id'], check['case_id'], repeat)
                    for scene in plan['scenarios'] for check in scene['atomic_checks']
                    for repeat in (1, 2)}
        slot_paths = list(_evidence_glob(selected / 'slots', '*.json'))
        slots = [read(path) for path in slot_paths]
        actual = {(slot['atom_id'], slot['case_id'], slot['repeat']) for slot in slots
                  if slot.get('judgment_completed') is True}
        if len(slots) != len(expected) or actual != expected:
            raise ValueError(f'Continuation has incomplete or duplicate slot coverage: {key}')
        resume_path = selected / 'resume-identity.json'
        if _evidence_exists(resume_path) or any(slot.get('batch_attempt') for slot in slots):
            evaluator = frozen.get('evaluator_code_sha256')
            if not isinstance(evaluator, str) or not evaluator \
                    or read(resume_path).get('evaluator') != evaluator:
                raise ValueError(f'Continuation resume evaluator fingerprint changed: {key}')
        calls, pairs = {}, {}
        for path, slot in zip(slot_paths, slots):
            process_path = _resolve_evidence(selected / slot['process'])
            if process_path.parent != selected:
                raise ValueError(f'Continuation process alias escapes its selected attempt: {key}')
            process = read(process_path)
            if process['model'] != row['judge'] or process['status'] != 'completed':
                raise ValueError(f'Continuation has an invalid judge invocation: {key}')
            invocation = _resolve_evidence(selected / process['invocation'])
            host_path = _resolve_evidence(invocation / 'host-validation.json')
            if invocation.parent != selected / 'invocations' or not host_path.is_relative_to(selected):
                raise ValueError(f'Continuation invocation escapes its selected attempt: {key}')
            host = read(host_path)
            if not slot.get('batch_attempt') and host.get('valid') is not True:
                raise ValueError(f'Continuation has a rejected selected vote: {key}')
            call_id = process['invocation_id']
            calls.setdefault(call_id, []).append((path.name, slot, process, host))
            pairs.setdefault((slot['atom_id'], slot['case_id']), set()).add(call_id)
        if any(len(pair) != 2 for pair in pairs.values()):
            raise ValueError(f'Continuation repeat votes share an invocation: {key}')
        conditions = set()
        for records in calls.values():
            _, slot, process, host = records[0]
            native = frozen.get('evaluator_code_sha256') is not None \
                or process.get('schema') == 'judge-invocation/v1'
            if native:
                invocation = _resolve_evidence(selected / process['invocation'])
                conditions.add(validate_continuation_condition(invocation, process, manifest['policy']))
            elif any(field in process for field in (
                    'request_parameters', 'temperature', 'api_protocol', 'endpoint_sha256')):
                raise ValueError(f'Continuation call condition lacks original native evidence: {key}')
            grouped = len(records) > 1 or any(slot.get('batch_attempt') for _, slot, _, _ in records)
            response_id = None
            if grouped:
                response_id = validate_continuation_group(selected, plan, records, manifest['policy'], key)
            elif native:
                parsed, response_id = validate_continuation_wire(invocation, process)
                checks = [(scene.get('id'), check) for scene in parsed.get('scenarios', [])
                          for check in scene.get('checks', [])]
                case = (slot.get('scenario_id'), slot['atom_id'], slot['case_id'])
                judgment_path = _resolve_evidence(selected / slot['judgment'])
                if judgment_path.parent != selected:
                    raise ValueError(f'Continuation judgment alias escapes its selected attempt: {key}')
                if parsed.get('valid') is not True or len(checks) != 1 \
                        or (checks[0][0], checks[0][1].get('atom_id'), checks[0][1].get('case_id')) != case \
                        or checks[0][1].get('status') != slot['verdict'] \
                        or host.get('normalized') != checks[0][1] \
                        or read(judgment_path) != parsed:
                    raise ValueError(f'Continuation single vote differs from its original native check: {key}')
            if response_id is not None:
                response_key = (process['endpoint_sha256'], process['model'], response_id)
                if response_key in seen_provider_responses:
                    raise ValueError(f'Continuation reused provider response cannot count as an independent judgment: {key}')
                seen_provider_responses.add(response_key)
        if len(conditions) > 1:
            raise ValueError(f'Continuation mixes actual judge call conditions/generation: {key}')
        if replace:
            replacements[key] = row
            item['selected'] = True
            item['replaced_output'] = previous['output']
    current.update(replacements)
    statuses[output_label(output)] = progress
    return attempts


def resource_outputs(extra=()):
    """Count frozen resource history and successfully validated new batches."""
    # The checked-in compatibility report records legacy resource-only roots
    # omitted by the layer plan. Never extend that set by scanning live data.
    raw = FROZEN_RESOURCE_REPORT.read_bytes()
    if hashlib.sha256(raw).hexdigest() != FROZEN_RESOURCE_REPORT_SHA256:
        raise ValueError('Frozen resource history report changed')
    roots = [ROOT, *(Path(entry['root']).resolve() for entry in PLAN['extra_roots'])]
    historical = {Path(path) for path in json.loads(raw)['resource_outputs']
                  if any(Path(path).is_relative_to(root) for root in roots)}
    outputs = historical | set(REGISTERED_RESOURCE_OUTPUTS) | set(CONTINUATION_OUTPUTS) | set(extra)
    return sorted(output for output in outputs if _evidence_scope(output)[0] is not None
                  or output.is_dir() and output.resolve() == output)


def resource_metrics(outputs=None):
    seen = {}
    result = {}
    for path in resource_outputs() if outputs is None else outputs:
        if _evidence_scope(path)[0] is None and not path.exists():
            continue
        for process_path in _evidence_glob(path, '**/invocations/*/process.json'):
            if not _resolve_evidence(process_path).is_relative_to(path.resolve()):
                raise ValueError(f'Resource invocation escapes its registered root: {process_path}')
            process = read(process_path)
            invocation = process.get('invocation_id')
            if not isinstance(invocation, str) or not invocation or invocation != process_path.parent.name:
                raise ValueError(f'Invalid resource invocation identity: {process_path}')
            digest = hashlib.sha256(json.dumps(
                process, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
            if invocation in seen:
                previous_digest, previous_path = seen[invocation]
                if digest != previous_digest:
                    raise ValueError(f'Conflicting invocation {invocation}: {previous_path} vs {process_path}')
                continue
            seen[invocation] = digest, process_path
            model = process.get('model') or 'unknown'
            row = result.setdefault(model, {'calls': 0, 'statuses': {}, 'prompt_tokens': 0,
                                            'completion_tokens': 0, 'total_tokens': 0,
                                            'usage_unavailable_calls': 0, 'usage_incomplete_calls': 0,
                                            'call_seconds_sum': 0.0})
            row['calls'] += 1
            status = process.get('status', 'unknown')
            row['statuses'][status] = row['statuses'].get(status, 0) + 1
            usage = process.get('usage') or {}
            prompt = usage.get('prompt_tokens', usage.get('input_tokens'))
            completion = usage.get('completion_tokens', usage.get('output_tokens'))
            total = usage.get('total_tokens')
            if total is None and prompt is not None and completion is not None:
                total = prompt + completion
            if prompt is None and completion is None and total is None:
                row['usage_unavailable_calls'] += 1
            if prompt is None or completion is None or total is None:
                row['usage_incomplete_calls'] += 1
            for field, value in (('prompt_tokens', prompt), ('completion_tokens', completion), ('total_tokens', total)):
                if value is not None:
                    row[field] += value
            duration = process.get('duration_seconds', process.get('wall_seconds'))
            if duration is not None:
                row['call_seconds_sum'] += duration
    return result


def _diagnostic_report(output, manifest_path):
    frozen_path = output / 'frozen-batch.json'
    frozen = read(frozen_path)
    manifest_path = Path(manifest_path).resolve() if manifest_path else resolve_manifest(output)
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    if frozen.get('manifest_sha256') != digest:
        raise ValueError('Diagnostic manifest does not match frozen-batch.json')
    rows, progress = collect(output, manifest_path)
    return {
        'schema': 'hardbench37-goal-progress/v1',
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'audit_engine': {'mode': 'diagnostic', 'output': str(output), 'manifest': str(manifest_path),
                         'manifest_sha256': digest},
        'parent_records': [row for _, row in sorted(rows.items())],
        'batch_status': {output_label(output): {
            field: progress.get(field) for field in ('status', 'finished_at', 'stop_reason')}},
        'resource_outputs': [str(output)],
    }


def _apply_discovered_batches(current, target, discovery, required):
    eligible = dict(discovery['eligible'])
    if required is not None and required not in eligible:
        rejected = next((d for d in discovery['legacy'] if d['output'] == output_label(required)), {})
        reason = rejected.get('binding_error') or rejected.get('classification') or 'not discovered'
        raise ValueError(f'Required batch not admitted: {required}: {reason}')
    statuses, errors = {}, []
    attempts = apply_continuation_outputs(
        current, target, statuses, mappings=eligible, defensive=True, deferred_errors=errors)
    published = [(output, manifest) for output, manifest in eligible.items()
                 if statuses[output_label(output)]['status'] != 'AUDIT_DEFERRED']
    if required is not None and required not in dict(published):
        reason = statuses[output_label(required)]['stop_reason']
        raise ValueError(f'Required batch failed continuation validation: {required}: {reason}')
    return published, statuses, attempts, errors


def _discovery_report(discovery, published, statuses, errors, attempts, *, official):
    if official:
        # Rejected batches may explain a failed publication or appear in a sandbox report.
        # They are not inputs to the canonical report.
        published_paths = {str(output) for output, _ in published}
        statuses = {output_label(output): statuses[output_label(output)] for output, _ in published}
        attempts = [item for item in attempts if item['output'] in published_paths]
        errors = []
    return {
        'discovery': {
            'batch_dirs_scanned': discovery['scanned'],
            'plan_known_batch_count': discovery['known_count'],
            'unknown_batch_count': len(discovery['legacy']) + len(discovery['eligible']),
            'eligible_new_batch_count': len(published) if official else len(discovery['eligible']),
            'unregistered_batch_count': len(discovery['legacy']),
            'deferred_validation_error_count': len(errors),
            'deferred_validation_errors': errors,
        },
        'discovered_unregistered_batches': [] if official else discovery['legacy'],
        'discovered_batch_status': {
            name: {field: progress.get(field) for field in ('status', 'finished_at', 'stop_reason')}
            for name, progress in statuses.items()},
        'discovered_continuation_attempts': attempts,
    }


def _recheck_publication(discovery, published):
    for output, manifest in published:
        progress_raw = _regular_bytes(output / 'progress.json')
        verified_manifest, approval_sha, _ = _approved_batch(output, progress_raw)
        if (verified_manifest, approval_sha) != (manifest, discovery['approvals'][output]):
            raise ValueError(f'Publication approval changed during audit: {output}')


def _official_audit(prepare_only, write, official, required):
    discovery = discover_unknown_batches()
    with _publication_reads(discovery):
        return _build_official_report(prepare_only, write, official, required, discovery)


def _build_official_report(prepare_only, write, official, required, discovery):
    base = {}
    statuses = {}
    target = set()
    for name in BASE_OUTPUTS:
        output = ROOT / name
        rows, statuses[name] = collect(output)
        base.update(rows)
        manifest = read(manifest_for(output))
        for task in manifest['tasks']:
            target.update((task['id'], parent) for parent in task['parent_ids'])
    step = collect_group(STEP_OUTPUTS, statuses)
    minimax_v10 = collect_group(MINIMAX_OUTPUTS, statuses)
    minimax_v11 = collect_group(MINIMAX_RECOVERY_OUTPUTS, statuses)
    minimax_v11_priority = collect_group(MINIMAX_RECOVERY_PRIORITY_OUTPUTS, statuses)
    minimax_v12 = collect_group(MINIMAX_PARTIAL_OUTPUTS, statuses)
    minimax_judgment_priority = collect_group(MINIMAX_JUDGMENT_PRIORITY_OUTPUTS, statuses)
    minimax_t097_v27 = collect_group(MINIMAX_T097_V27_LINEAGE_OUTPUTS, statuses)
    minimax_v15 = collect_group(MINIMAX_FRESH_OUTPUTS, statuses)
    minimax_v21 = collect_group(MINIMAX_FRESH_PRIORITY_OUTPUTS, statuses)
    minimax_v27 = collect_group(MINIMAX_FAILED_V27_PRIORITY_OUTPUTS, statuses)
    minimax_v28 = collect_group(MINIMAX_INFRASTRUCTURE_V28_PRIORITY_OUTPUTS, statuses)
    minimax_v28_source_rows = dict(minimax_v28)
    minimax_v29 = collect_group(MINIMAX_TARGETED_V29_PRIORITY_OUTPUTS, statuses)
    minimax_v30 = collect_group(MINIMAX_INFRASTRUCTURE_V30_PRIORITY_OUTPUTS, statuses)
    minimax_v30_source_rows = dict(minimax_v30)
    minimax_v33 = collect_group(MINIMAX_TARGETED_V33_PRIORITY_OUTPUTS, statuses)
    minimax_v34 = collect_group(MINIMAX_TARGETED_V34_PRIORITY_OUTPUTS, statuses)
    minimax_v35 = collect_group(MINIMAX_TARGETED_V35_PRIORITY_OUTPUTS, statuses)
    minimax_v36 = collect_group(MINIMAX_TARGETED_V36_PRIORITY_OUTPUTS, statuses)
    minimax_v37 = collect_group(MINIMAX_TARGETED_V37_PRIORITY_OUTPUTS, statuses)
    minimax_v38 = collect_group(MINIMAX_TARGETED_V38_PRIORITY_OUTPUTS, statuses)
    minimax_v40 = collect_group(MINIMAX_TARGETED_V40_PRIORITY_OUTPUTS, statuses)
    minimax_v45 = collect_group(MINIMAX_TARGETED_V45_PRIORITY_OUTPUTS, statuses)
    step_v23_historical, step_historical_superseded = collect_latest_history(
        STEP_ZERO_VOTE_HISTORICAL_OUTPUTS, statuses)
    step_v24 = collect_group(STEP_ZERO_VOTE_PRIORITY_OUTPUTS, statuses)
    t095 = collect_t095(statuses)
    t095_latest = t095['T095', 'C10#1']
    if t095_latest['status'] != 'INCOMPLETE_DO_NOT_JUDGE' \
            or t095_latest.get('judgment_status') != 'NOT_JUDGED' \
            or t095_latest.get('completed_slots') != 0 or valid_vote_count(('T095', 'C10#1'), t095_latest):
        raise ValueError('Latest selected T095/C10#1 must remain zero-vote INCOMPLETE_DO_NOT_JUDGE')
    v15_manifest = next(iter(MINIMAX_FRESH_OUTPUTS.values()))
    v21_manifest = next(iter(MINIMAX_FRESH_PRIORITY_OUTPUTS.values()))
    v27_manifest = next(iter(MINIMAX_FAILED_V27_PRIORITY_OUTPUTS.values()))
    fresh_manifest_scope(v15_manifest, minimax_v15, target)
    v21_scope = fresh_manifest_scope(v21_manifest, minimax_v21, target)
    v27_scope = fresh_manifest_scope(v27_manifest, minimax_v27, target)
    v21_provenance = fresh_priority_provenance(v21_scope)
    v26_output = next(iter(MINIMAX_INFRASTRUCTURE_V26_RESOURCE_OUTPUTS))
    v26_progress = read(v26_output / 'progress.json')
    infrastructure_v26_history = {
        'output': str(v26_output),
        'batch_status': v26_progress['status'],
        'parent_status_counts': dict(Counter(
            row['status'] for task in v26_progress['tasks'].values() for row in task['parents'])),
        'selected_for_current': False,
    }
    minimax_v28_scopes = {}
    minimax_v28_scope = set()
    for output, manifest_path in MINIMAX_INFRASTRUCTURE_V28_PRIORITY_OUTPUTS.items():
        rows = {key: row for key, row in minimax_v28.items() if Path(row['output']) == output}
        expected_count = 39 if output.name.endswith('-a') else 40
        scope = minimax_v28_manifest_scope(manifest_path, rows, target, expected_count)
        require_disjoint(minimax_v28_scope, scope, 'Earlier MiniMax v28 scope', str(manifest_path))
        minimax_v28_scopes[output_label(output)] = scope
        minimax_v28_scope.update(scope)
    v30_manifest = next(iter(MINIMAX_INFRASTRUCTURE_V30_PRIORITY_OUTPUTS.values()))
    minimax_v30_scope = minimax_v30_manifest_scope(v30_manifest, minimax_v30, target)
    v30_exclusions = {('T023', 'C7#6'), ('T010', 'H01'), ('T009', 'C5#8')}
    expected_v30_scope = minimax_v28_scopes['output-minimax-infrastructure-v28-b'] - v30_exclusions
    if minimax_v30_scope != expected_v30_scope:
        raise ValueError('MiniMax v30-b scope is not v28B minus the three explicit exclusions')
    expected_historical = {
        ('T092', 'C10#1'), ('T009', 'C5#2'), ('T098', 'C10#7'), ('T102', 'C10#7'),
        ('T111', 'H08'), ('T115', 'H01'), ('T111', 'C10#7')}
    if set(step_v23_historical) != expected_historical:
        raise ValueError('Step historical latest-state scope differs from the seven expected parents')
    for key, row in step_v23_historical.items():
        if row['judge'] != 'step-5-preview':
            raise ValueError(f'Step historical latest state has the wrong judge: {key}')
        if row['status'] != 'COMPLETED' and valid_vote_count(key, row):
            raise ValueError(f'Step historical non-completed state contains valid votes: {key}')
    step_historical_completed = {
        key: row for key, row in step_v23_historical.items() if row['status'] == 'COMPLETED'}
    expected_completed_history = {('T098', 'C10#7'), ('T111', 'H08')}
    if set(step_historical_completed) != expected_completed_history:
        raise ValueError('Only T098/C10#7 and T111/H08 may be carried forward as completed Step history')
    step_historical_tasks = {}
    for key, row in step_historical_completed.items():
        output = Path(row['output'])
        scope, tasks = step_zero_vote_manifest_scope(
            STEP_ZERO_VOTE_HISTORICAL_OUTPUTS[output], {key: row}, target)
        if scope != {key}:
            raise ValueError(f'Completed Step history has an unexpected scope: {scope}')
        step_historical_tasks.update(tasks)
    step_v24_scope = set()
    step_v24_tasks = {}
    for output, manifest_path in STEP_ZERO_VOTE_PRIORITY_OUTPUTS.items():
        rows = {key: row for key, row in step_v24.items() if Path(row['output']) == output}
        scope, tasks = step_zero_vote_manifest_scope(manifest_path, rows, target)
        require_disjoint(step_v24_scope, scope, 'Earlier Step zero-vote manifest', str(manifest_path))
        step_v24_scope.update(scope)
        step_v24_tasks.update(tasks)
    expected_step_scope = {
        ('T092', 'C10#1'), ('T100', 'C10#7'), ('T111', 'C10#7'), ('T102', 'C10#7'),
        ('T025', 'H05')}
    if step_v24_scope != expected_step_scope:
        raise ValueError(
            f'Latest Step priority must contain exactly T092, T100, T111, T102 and T025: {sorted(step_v24_scope)}')
    t100_key = 'T100', 'C10#7'
    t100_recovery = read(ROOT / 'manifest-step-t100-c10-7-prebuilt-v42.json')['v42_recovery']
    expected_t100_source = ROOT / 'output-step-t100-c10-7-infrastructure-v41'
    if t100_recovery['source_output'] != str(expected_t100_source):
        raise ValueError('T100 v42 source is not the latest Step v41 attempt')
    require_disjoint(step_v24_scope, {('T121', 'C10#7')},
                     'Latest Step v44/v42/v38/v45 scope', 'MiniMax targeted v38 scope')
    require_disjoint(step_v24_scope - {('T111', 'C10#7')}, minimax_v28_scope,
                     'Latest Step priority scope except explicit T111 takeover', 'MiniMax infrastructure v28 scope')
    require_disjoint(step_v24_scope, minimax_v30_scope,
                     'Latest Step priority scope', 'MiniMax infrastructure v30 in-flight scope')
    require_disjoint(step_v24_scope, {('T020', 'H02'), ('T018', 'C6#15'), ('T023', 'H08')},
                     'Latest Step priority scope', 'MiniMax targeted v34 in-flight scope')
    require_disjoint(step_v24_scope, {('T115', 'H01'), ('T018', 'C6#15')},
                     'Latest Step priority scope', 'MiniMax targeted v35 in-flight scope')

    require_disjoint(step, minimax_v10, 'Step v8', 'MiniMax v10')
    require_disjoint(step, t095, 'Step v8', 'T095 formal Step')
    require_disjoint(minimax_v10, minimax_v11, 'MiniMax v10', 'MiniMax v11')
    require_zero_vote_takeover(step, minimax_v11, 'Step v8', 'MiniMax v11')
    require_disjoint(t095, minimax_v11, 'T095 formal Step', 'MiniMax v11')
    require_disjoint(minimax_v11, minimax_v12, 'MiniMax v11', 'MiniMax v12')
    require_disjoint(t095, minimax_v12, 'T095 formal Step', 'MiniMax v12')
    require_disjoint(minimax_v10, minimax_v11_priority, 'MiniMax v10', 'MiniMax v11 priority')
    require_disjoint(minimax_v12, minimax_v11_priority, 'MiniMax v12', 'MiniMax v11 priority')
    require_disjoint(t095, minimax_v11_priority, 'T095 formal Step', 'MiniMax v11 priority')
    for name, group in (('Step v8', step), ('MiniMax v11', minimax_v11),
                        ('MiniMax v11 priority', minimax_v11_priority), ('T095 formal Step', t095)):
        require_disjoint(group, minimax_judgment_priority, name, 'MiniMax judgment priority')
    for name, group in (('MiniMax v10', minimax_v10), ('MiniMax v11', minimax_v11),
                        ('MiniMax v11 priority', minimax_v11_priority),
                        ('MiniMax judgment priority', minimax_judgment_priority), ('T095 formal Step', t095)):
        require_disjoint(group, minimax_t097_v27, name, 'MiniMax T097 v27 lineage')
    for name, group in (('MiniMax v10', minimax_v10), ('MiniMax v11', minimax_v11),
                        ('MiniMax v11 priority', minimax_v11_priority), ('MiniMax v12/v13b', minimax_v12),
                        ('MiniMax judgment priority', minimax_judgment_priority),
                        ('MiniMax T097 v27 lineage', minimax_t097_v27), ('T095 formal Step', t095)):
        require_disjoint(group, minimax_v15, name, 'MiniMax fresh v15')
        if name not in {'MiniMax v11', 'MiniMax v11 priority'}:
            require_disjoint(group, minimax_v21, name, 'MiniMax fresh v21 priority')
    require_zero_vote_takeover(minimax_v11_priority, minimax_v21,
                               'MiniMax v11 priority', 'MiniMax fresh v21 priority')

    preserved_completed = []
    t097_v27_takeover = validate_t097_v27_lineage(step, minimax_v12, minimax_t097_v27)
    preserve_completed_takeovers(step, minimax_v15, 'Step v8', 'MiniMax fresh v15', preserved_completed)
    for key in sorted(set(minimax_v11) & set(minimax_v11_priority)):
        older, newer = minimax_v11[key], minimax_v11_priority[key]
        if older['judge'] != newer['judge']:
            raise ValueError(f'Recovery priority would mix judges for {key}')
        if older['status'] == 'COMPLETED' and newer['status'] != 'COMPLETED':
            preserved_completed.append({'task': key[0], 'parent': key[1],
                                        'preserved_output': older['output'],
                                        'pending_output': newer['output'],
                                        'pending_status': newer['status']})
            del minimax_v11_priority[key]
    for key, newer in minimax_judgment_priority.items():
        for older_group in (minimax_v10, minimax_v12):
            if key not in older_group:
                continue
            older = older_group[key]
            if older['judge'] != newer['judge']:
                if older['status'] == 'COMPLETED' or valid_vote_count(key, older):
                    raise ValueError(f'Judgment priority would mix judges or discard votes for {key}')
                continue
            if older['status'] == 'COMPLETED' and newer['status'] != 'COMPLETED':
                raise ValueError(f'Judgment priority would downgrade a completed parent: {key}')

    # Explicit priority layers replace whole parents and both judgments, never individual votes.
    current = {**base, **minimax_v10, **step, **minimax_v11, **minimax_v11_priority,
               **minimax_v12, **minimax_judgment_priority, **minimax_t097_v27, **t095, **minimax_v15}
    v21_older = {}
    for key in minimax_v21:
        source_row = v21_provenance[key]
        source = source_row['candidate_source']
        if source == 'output-minimax-step-recovery-pool-1-v11b':
            if key not in minimax_v11:
                if source_row.get('source_status') != 'NOT_STARTED':
                    raise ValueError(f'Fresh v21 source row is missing but was not audited NOT_STARTED: {key}')
                continue
            if Path(minimax_v11[key]['output']).name != source:
                raise ValueError(f'Fresh v21 parent is not backed by its audited v11b source: {key}')
            v21_older[key] = minimax_v11[key]
        else:
            if key in minimax_v11:
                require_zero_vote_takeover({key: minimax_v11[key]}, {key: minimax_v21[key]},
                                           'MiniMax v11b overlap', 'MiniMax fresh v21 v15 provenance')
            if key not in current:
                raise ValueError(f'Fresh v21 parent has no current parent record: {key}')
            v21_older[key] = minimax_v15.get(key, current[key])
    preserve_completed_takeovers(v21_older, minimax_v21, 'MiniMax v11b/v15',
                                 'MiniMax fresh v21 priority', preserved_completed)
    current.update(minimax_v21)
    failed_v27_audit = apply_failed_v27_priority(
        minimax_v21, minimax_v27, v27_scope, current, preserved_completed)
    minimax_v28_audit = apply_minimax_running_priority(
        minimax_v28, minimax_v28_scope, current, preserved_completed,
        'MiniMax current through failed v27', 'MiniMax infrastructure v28 priority')
    minimax_v29_audit = apply_minimax_targeted_v29_priority(
        minimax_v29, minimax_v21, current, preserved_completed)
    minimax_v30_audit = apply_minimax_running_priority(
        minimax_v30, minimax_v30_scope, current, preserved_completed,
        'MiniMax current through targeted v29', 'MiniMax infrastructure v30-b priority')
    minimax_v33_lineage = validate_minimax_v33_lineage(minimax_v28_source_rows, minimax_v33)
    minimax_v33_previous_completed = [
        f'{task}/{parent}' for task, parent in sorted(minimax_v33)
        if current[task, parent]['status'] == 'COMPLETED']
    minimax_v33_audit = apply_minimax_running_priority(
        minimax_v33, set(minimax_v33), current, preserved_completed,
        'MiniMax current through v30', 'MiniMax targeted v33 priority')
    minimax_v33_audit['lineage'] = minimax_v33_lineage
    minimax_v33_audit['previous_completed_parents'] = minimax_v33_previous_completed
    minimax_v33_audit['net_completed_increase'] = (
        minimax_v33_audit['completed_replacement_count'] - len(minimax_v33_previous_completed))
    minimax_v34_validation = validate_minimax_v34_lineage(
        minimax_v30_source_rows, current, minimax_v34)
    t023_v34_key = 'T023', 'H08'
    if t023_v34_key in minimax_v34 and minimax_v34[t023_v34_key]['status'] != 'COMPLETED':
        del minimax_v34[t023_v34_key]
    minimax_v34_audit = apply_minimax_running_priority(
        minimax_v34, {('T020', 'H02'), ('T018', 'C6#15'), t023_v34_key},
        current, preserved_completed, 'MiniMax current through v33', 'MiniMax targeted v34 priority')
    minimax_v34_audit.update(minimax_v34_validation)
    minimax_v34_audit['t023_waiting_for_completion'] = t023_v34_key not in minimax_v34
    minimax_v35_validation = validate_minimax_v35_lineage(current, step_v23_historical, minimax_v35)
    minimax_v35_audit = apply_minimax_running_priority(
        minimax_v35, {('T115', 'H01'), ('T018', 'C6#15')}, current, preserved_completed,
        'MiniMax current through v34', 'MiniMax targeted v35 priority')
    minimax_v35_audit.update(minimax_v35_validation)
    minimax_v36_lineage = validate_minimax_v36_lineage(current, minimax_v36)
    minimax_v36_audit = apply_minimax_running_priority(
        minimax_v36, {('T018', 'C6#15')}, current, preserved_completed,
        'MiniMax current through v35', 'MiniMax targeted v36 priority')
    minimax_v36_audit['lineage'] = minimax_v36_lineage
    minimax_v37_validation = validate_minimax_v37_lineage(current, minimax_v37)
    v37_noncompleted = [
        f'{task}/{parent}' for (task, parent), row in sorted(minimax_v37.items())
        if row['status'] != 'COMPLETED']
    minimax_v37_selected = {
        key: row for key, row in minimax_v37.items() if row['status'] == 'COMPLETED'}
    minimax_v37_audit = apply_minimax_running_priority(
        minimax_v37_selected, {('T092', 'C10#1'), ('T097', 'C10#1')},
        current, preserved_completed, 'MiniMax current through v36', 'MiniMax targeted v37 priority')
    minimax_v37_audit.update(minimax_v37_validation)
    minimax_v37_audit['observed_parent_count'] = len(minimax_v37)
    minimax_v37_audit['noncompleted_not_selected'] = v37_noncompleted
    minimax_v38_lineage = validate_minimax_v38_lineage(current, minimax_v38)
    minimax_v38_selected = {
        key: row for key, row in minimax_v38.items() if row['status'] == 'COMPLETED'}
    minimax_v38_audit = apply_minimax_running_priority(
        minimax_v38_selected, {('T121', 'C10#7')}, current, preserved_completed,
        'MiniMax current through v37', 'MiniMax targeted v38 priority')
    minimax_v38_audit['lineage'] = minimax_v38_lineage
    minimax_v38_audit['noncompleted_not_selected'] = [
        f'{task}/{parent}' for (task, parent), row in sorted(minimax_v38.items())
        if row['status'] != 'COMPLETED']
    require_complete_double_judgment(minimax_v40, 'MiniMax targeted v40')
    minimax_v40_selected = {
        key: row for key, row in minimax_v40.items() if row['status'] == 'COMPLETED'}
    minimax_v40_audit = apply_minimax_running_priority(
        minimax_v40_selected, {('T092', 'C10#1')}, current, preserved_completed,
        'MiniMax current through v38', 'MiniMax targeted v40 priority')
    minimax_v40_audit['observed_parent_count'] = len(minimax_v40)
    minimax_v40_audit['noncompleted_not_selected'] = [
        f'{task}/{parent}' for (task, parent), row in sorted(minimax_v40.items())
        if row['status'] != 'COMPLETED']
    v45_recovery = read(next(iter(MINIMAX_TARGETED_V45_PRIORITY_OUTPUTS.values())))['v45_recovery']
    expected_v45_fields = {
        'source_output': str(ROOT / 'output-minimax-t115-h01-judge-v36'),
        'source_planned_slots': 2, 'source_completed_slots': 0,
        'judge_model': 'MiniMax-M3.1-Flash', 'other_judge_models_allowed': False,
        'fresh_review': True, 'fresh_capture': True, 'fresh_judgment': True,
        'review_reuse': False, 'capture_reuse': False, 'reuse_acquisition': False,
        'full_parent_double_judgment': True, 'expected_double_judgment_slots': 2,
        'valid_vote_parents_in_scope': 0, 'valid_votes_in_scope': 0,
        'new_parent_has_old_votes': False, 'migrate_step_judgments': False,
        'migrate_minimax_judgments': False, 'historical_tickets_modified': False,
    }
    for field, expected in expected_v45_fields.items():
        if v45_recovery.get(field) != expected:
            raise ValueError(f'T115 v45 manifest mismatch for {field}: {v45_recovery.get(field)!r}')
    require_complete_double_judgment(minimax_v45, 'MiniMax targeted v45')
    minimax_v45_selected = {
        key: row for key, row in minimax_v45.items() if row['status'] == 'COMPLETED'}
    minimax_v45_audit = apply_minimax_running_priority(
        minimax_v45_selected, {('T115', 'H01')}, current, preserved_completed,
        'MiniMax current through v40', 'MiniMax targeted v45 priority')
    minimax_v45_audit['observed_parent_count'] = len(minimax_v45)
    minimax_v45_audit['noncompleted_not_selected'] = [
        f'{task}/{parent}' for (task, parent), row in sorted(minimax_v45.items())
        if row['status'] != 'COMPLETED']

    older_groups = (
        ('Base', base), ('MiniMax v10', minimax_v10), ('Step v8', step),
        ('MiniMax v11', minimax_v11), ('MiniMax v11 priority', minimax_v11_priority),
        ('MiniMax v12/v13b', minimax_v12), ('MiniMax judgment priority', minimax_judgment_priority),
        ('MiniMax T097 v27 lineage', minimax_t097_v27),
        ('T095 formal Step', t095), ('MiniMax fresh v15', minimax_v15),
        ('MiniMax fresh v21 priority', minimax_v21), ('MiniMax failed v27 priority', minimax_v27),
        ('MiniMax infrastructure v28 priority', minimax_v28),
        ('MiniMax targeted v29 priority', minimax_v29),
        ('MiniMax infrastructure v30-b priority', minimax_v30),
        ('MiniMax targeted v33 priority', minimax_v33),
        ('MiniMax targeted v34 priority', minimax_v34),
        ('MiniMax targeted v35 priority', minimax_v35),
        ('MiniMax targeted v36 priority', minimax_v36),
        ('MiniMax targeted v37 priority', minimax_v37_selected),
        ('MiniMax targeted v38 priority', minimax_v38_selected),
        ('MiniMax targeted v40 priority', minimax_v40_selected),
        ('MiniMax targeted v45 priority', minimax_v45_selected),
        ('Step v23 historical', step_v23_historical),
    )
    historical_older_groups = tuple(
        (name, group) for name, group in older_groups if name != 'Step v23 historical')
    step_historical_selected, step_historical_takeover_audit = apply_step_zero_vote_priority(
        step_historical_completed, set(step_historical_completed), step_historical_tasks,
        current, v21_scope, minimax_v21, historical_older_groups, t095)
    step_v24_selected, step_v24_takeover_audit = apply_step_zero_vote_priority(
        step_v24, step_v24_scope, step_v24_tasks, current, v21_scope, minimax_v21,
        older_groups, t095, allowed_step_vote_history={t100_key: 22})
    continuation_attempts = apply_continuation_outputs(current, target, statuses)
    published, discovered_statuses, discovered_attempts, deferred_errors = \
        _apply_discovered_batches(current, target, discovery, required)
    main_ruling = discover_main_ruling()

    pending = target - set(current)
    parent_counts = Counter(row['status'] for row in current.values())
    by_judge = Counter(row['judge'] for row in current.values() if row['status'] == 'COMPLETED')
    quality = quality_metrics(current, target)
    tasks = {}
    for task, parent in current:
        tasks.setdefault(task, Counter())[current[task, parent]['status']] += 1
    metrics = pair_metrics(current)
    resources = resource_outputs(extra=[output for output, _ in published])
    costs = resource_metrics(resources)
    report = {
        'schema': 'hardbench37-goal-progress/v1',
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'output_mappings': {
            'step_v8': {str(output): str(manifest) for output, manifest in STEP_OUTPUTS.items()},
            'step_zero_vote_v24_priority': {
                str(output): str(manifest) for output, manifest in STEP_ZERO_VOTE_PRIORITY_OUTPUTS.items()},
            'step_zero_vote_v23_historical': {
                str(output): str(manifest) for output, manifest in STEP_ZERO_VOTE_HISTORICAL_OUTPUTS.items()},
            'minimax_v10': {str(output): str(manifest) for output, manifest in MINIMAX_OUTPUTS.items()},
            'minimax_v11': {str(output): str(manifest) for output, manifest in MINIMAX_RECOVERY_OUTPUTS.items()},
            'minimax_v12': {str(output): str(manifest) for output, manifest in MINIMAX_PARTIAL_OUTPUTS.items()},
            'minimax_judgment_priority': {str(output): str(manifest) for output, manifest in MINIMAX_JUDGMENT_PRIORITY_OUTPUTS.items()},
            'minimax_t097_v27_lineage_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_T097_V27_LINEAGE_OUTPUTS.items()},
            'minimax_fresh_v15': {str(output): str(manifest) for output, manifest in MINIMAX_FRESH_OUTPUTS.items()},
            'minimax_fresh_v21_priority': {str(output): str(manifest) for output, manifest in MINIMAX_FRESH_PRIORITY_OUTPUTS.items()},
            'minimax_failed_v27_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_FAILED_V27_PRIORITY_OUTPUTS.items()},
            'minimax_infrastructure_v28_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_INFRASTRUCTURE_V28_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v29_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V29_PRIORITY_OUTPUTS.items()},
            'minimax_infrastructure_v30_b_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_INFRASTRUCTURE_V30_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v33_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V33_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v34_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V34_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v35_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V35_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v36_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V36_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v37_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V37_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v38_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V38_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v40_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V40_PRIORITY_OUTPUTS.items()},
            'minimax_targeted_v45_priority': {
                str(output): str(manifest) for output, manifest in MINIMAX_TARGETED_V45_PRIORITY_OUTPUTS.items()},
            'continuation': {
                str(output): str(manifest) for output, manifest in CONTINUATION_OUTPUTS.items()},
            'step_t092_historical_resource_only': sorted(
                str(output) for output in STEP_T092_HISTORICAL_RESOURCE_OUTPUTS),
            'step_t100_historical_resource_only': sorted(
                str(output) for output in STEP_T100_HISTORICAL_RESOURCE_OUTPUTS),
            'step_latest_historical_resource_only': sorted(
                str(output) for output in STEP_LATEST_HISTORICAL_RESOURCE_OUTPUTS),
            'minimax_t115_v36_historical_resource_only': sorted(
                str(output) for output in MINIMAX_T115_V36_HISTORICAL_RESOURCE_OUTPUTS),
            'minimax_v37_failed_resource_only': sorted(
                str(output) for output in MINIMAX_V37_FAILED_RESOURCE_OUTPUTS),
            'step_v36_original_resource_only': sorted(
                str(output) for output in STEP_V36_ORIGINAL_RESOURCE_OUTPUTS),
            'minimax_v34_failed_resource_only': sorted(
                str(output) for output in MINIMAX_V34_FAILED_RESOURCE_OUTPUTS),
            'minimax_infrastructure_v26_resource_only': sorted(
                str(output) for output in MINIMAX_INFRASTRUCTURE_V26_RESOURCE_OUTPUTS),
            'minimax_fresh_v21_source_audit': str(MINIMAX_FRESH_PRIORITY_SOURCE_AUDIT),
            't095_priority': [
                {'priority': priority, 'name': name,
                 'outputs': {str(output): str(manifest) for output, manifest in mappings.items()},
                 'allowed_parents': sorted(parent for _, parent in allowed_parents)}
                for priority, (name, mappings, allowed_parents) in enumerate(T095_PRIORITY_OUTPUTS, 1)
            ],
        },
        't095_selected_sources': {parent: row['output'] for (task, parent), row in t095.items()},
        't095_selected_status': {parent: row['status'] for (task, parent), row in t095.items()},
        'fresh_v15_selected_parent_count': len(minimax_v15),
        'fresh_v21_selected_parent_count': len(minimax_v21),
        'fresh_v21_selected_sources': {
            f'{task}/{parent}': {'output': row['output'],
                                 'candidate_source': v21_provenance[task, parent]['candidate_source']}
            for (task, parent), row in sorted(minimax_v21.items())
        },
        't097_v27_lineage_takeover': t097_v27_takeover,
        'failed_v27_priority': failed_v27_audit,
        'infrastructure_v28_priority': {
            **minimax_v28_audit,
            'scope_counts': {name: len(scope) for name, scope in minimax_v28_scopes.items()},
            'disjoint_scope_count': len(minimax_v28_scope),
            'step_latest_scope_overlap': [
                f'{task}/{parent}' for task, parent in sorted(step_v24_scope & minimax_v28_scope)],
            'allowed_step_takeover_overlap': ['T111/C10#7'],
        },
        'targeted_v29_priority': minimax_v29_audit,
        'infrastructure_v30_b_priority': {
            **minimax_v30_audit,
            'excluded_parents': [f'{task}/{parent}' for task, parent in sorted(v30_exclusions)],
            'derived_from_v28_b_scope': True,
            'step_latest_scope_overlap': [],
        },
        'targeted_v33_priority': minimax_v33_audit,
        'targeted_v34_priority': minimax_v34_audit,
        'targeted_v35_priority': minimax_v35_audit,
        'targeted_v36_priority': minimax_v36_audit,
        'targeted_v37_priority': minimax_v37_audit,
        'targeted_v38_priority': minimax_v38_audit,
        'targeted_v40_priority': minimax_v40_audit,
        'targeted_v45_priority': minimax_v45_audit,
        'continuation_attempts': continuation_attempts,
        'parent_records': [row for _, row in sorted(current.items())],
        'infrastructure_v26_resource_history': infrastructure_v26_history,
        'step_latest_recovery_version': 'T092=v44,T100=v42,T111=v38,T102=v42,T025=v45',
        'step_latest_recovery_version_scope': (
            'Legacy Step priority layer only. continuation_attempts records subsequent runs; '
            'parent_records is authoritative for current selected outputs and statuses.'),
        'step_v24_scope': [f'{task}/{parent}' for task, parent in sorted(step_v24_scope)],
        'step_v24_selected_parent_count': len(step_v24_selected),
        'step_v24_selected_sources': {
            f'{task}/{parent}': row['output'] for (task, parent), row in sorted(step_v24_selected.items())},
        'step_v24_takeover_audit': step_v24_takeover_audit,
        'step_historical_completed_selected_parent_count': len(step_historical_selected),
        'step_historical_completed_selected_sources': {
            f'{task}/{parent}': row['output'] for (task, parent), row in sorted(step_historical_selected.items())},
        'step_historical_completed_takeover_audit': step_historical_takeover_audit,
        'step_v23_historical_parent_count': len(step_v23_historical),
        'step_historical_superseded': step_historical_superseded,
        'step_v23_historical_sources': {
            f'{task}/{parent}': {'output': row['output'], 'status': row['status'],
                                 'judge': row['judge'], 'valid_votes': valid_vote_count((task, parent), row)}
            for (task, parent), row in sorted(step_v23_historical.items())
        },
        'judgment_pair_metrics': metrics,
        'resource_metrics_by_model': costs,
        'resource_outputs': [str(output) for output in resources],
        'target_parent_count': len(target),
        'pending_parent_count': len(pending),
        'current_parent_records': len(current),
        'status_counts': dict(parent_counts),
        'completed_by_judge': dict(by_judge),
        'preserved_completed_during_recovery': preserved_completed,
        'quality_hold_registry': str(QUALITY_HOLD_REGISTRY),
        'quality_certification_scope': (
            'Selected workflow completion minus active reviewed quality holds; '
            'not a full historical vote replay through the current atomic gate, '
            'not a game PASS count and not an accuracy estimate.'),
        **quality,
        'tasks': {task: dict(counts) for task, counts in tasks.items()},
        'batch_status': {name: {'status': p['status'], 'finished_at': p['finished_at'], 'stop_reason': p.get('stop_reason')}
                         for name, p in statuses.items()},
        'policy': 'Explicit T095 priority runs through v10, whose latest C10#1-only result remains zero-vote INCOMPLETE_DO_NOT_JUDGE; every running MiniMax layer preserves earlier COMPLETED rows. Infrastructure v28 A/B through targeted v37 retain their validated lineages and no-mixing guards, including the T097 key2 fresh lineage and key1 resource-only history. Targeted v38 follows v37: T121/C10#1 requires fresh review/capture and four fresh MiniMax judgments across a02/a03, keeps the historical two a02 PASS votes unmigrated, requires two a03 UNKNOWN votes, and only a COMPLETED whole parent replaces old NEEDS_ATTENTION. Targeted v40 follows v38: T092/C10#1 remains unselected while its fresh review is ERROR, and only a COMPLETED whole parent with all twenty-two same-judge votes may replace the old row. Latest Step priority covers T092/C10#1 v44, T100/C10#7 v42, T111/C10#7 v38, T102/C10#7 v42 and T025/H05 v45. Superseded Step T092 v41/v42/v43, T100 v38/v39/v40/v41 and T102 v33/v40/v41 are retained as resource-only history. T092 v44 and T100 v42 remain unselected while ERROR; T102 v42 and T025 v45 are selected only when COMPLETED with their full forty- and two-slot double judgments. T092 v44 requires twenty-two fresh Step judgments before takeover. T100 v42 requires twenty-eight fresh Step judgments and never migrates its twenty-two non-completed Step v8 votes or MiniMax ERROR; only that explicit historical Step vote set is allowed by the takeover guard. MiniMax targeted v45 follows v40: T115/H01 requires fresh review/capture and two fresh MiniMax judgments, retains v36 as resource-only history and selects only a COMPLETED whole parent. All latest Step outputs require fresh review/capture and complete double judgments before replacing old zero-vote ERROR rows. T098/C10#7 v27, T111/H08 v30, T165/H02 v29, T020/H02 v34b and T023/H08 v34 remain selected. All historical outputs remain in globally deduplicated resource accounting. Legacy report names are retained.',
        # ---- v2 additions (backward-compatible new fields) ----
        'audit_engine': {
            'engine': 'audit_goal_progress_v2',
            'schema': 'hardbench37-audit-engine/v2',
            'layer_plan': {
                'path': str(PLAN_PATH),
                'sha256': hashlib.sha256(PLAN_PATH.read_bytes()).hexdigest(),
                'schema': PLAN['schema'],
                'layers': len(PLAN['layers']),
            },
            'manifest_binding': 'frozen-batch.json manifest_sha256 (sibling/name-convention fallbacks)',
            'new_batch_policy': {
                **PLAN['new_batch_policy'],
                'pre_cutoff_action': 'sandbox diagnostics only; never selected',
                'post_cutoff_action': 'require FINISHED, evidence-bound launch acceptance and orchestrator approval, '
                                      'and continuation validation',
            },
            'applied_new_batches': [
                {'output': output_label(output), 'manifest': str(manifest),
                 'finished_at': discovery['eligible_timestamps'][str(output)]}
                for output, manifest in published],
            'applied_new_batch_count': len(published),
        },
        **_discovery_report(discovery, published, discovered_statuses, deferred_errors,
                            discovered_attempts, official=official),
        'closure_main_ruling': main_ruling,
    }
    snapshot = {}
    if not prepare_only:
        snapshot = write_goal_progress(report, write, official=official,
                                       before_replace=lambda: _recheck_publication(discovery, published))
    print(json.dumps({
        'current_parent_records': len(current), 'pending_parent_count': len(pending),
        'status_counts': dict(parent_counts), 'completed_by_judge': dict(by_judge),
        't097_v27_selected_valid_votes': t097_v27_takeover['selected_valid_votes'],
        't097_v27_selected_planned_slots': t097_v27_takeover['selected_planned_slots'],
        't009_v29_selected_valid_votes': minimax_v29_audit['t009_lineage']['selected_valid_votes'],
        't009_v29_selected_planned_slots': minimax_v29_audit['t009_lineage']['selected_planned_slots'],
        't165_v29_selected_status': minimax_v29_audit['t165_selected_status'],
        't095_v10_selected_status': t095_latest['status'],
        'failed_v27_scope_count': failed_v27_audit['scope_count'],
        'failed_v27_effective_replacement_count': failed_v27_audit['effective_replacement_count'],
        'failed_v27_completed_replacement_count': failed_v27_audit['completed_replacement_count'],
        'infrastructure_v28_scope_count': minimax_v28_audit['scope_count'],
        'infrastructure_v28_published_parent_count': minimax_v28_audit['published_parent_count'],
        'infrastructure_v28_effective_replacement_count': minimax_v28_audit['effective_replacement_count'],
        'infrastructure_v28_completed_replacement_count': minimax_v28_audit['completed_replacement_count'],
        'infrastructure_v28_preserved_completed_count': minimax_v28_audit['preserved_completed_count'],
        'infrastructure_v30_b_scope_count': minimax_v30_audit['scope_count'],
        'infrastructure_v30_b_published_parent_count': minimax_v30_audit['published_parent_count'],
        'infrastructure_v30_b_effective_replacement_count': minimax_v30_audit['effective_replacement_count'],
        'infrastructure_v30_b_completed_replacement_count': minimax_v30_audit['completed_replacement_count'],
        'infrastructure_v30_b_preserved_completed_count': minimax_v30_audit['preserved_completed_count'],
        'targeted_v33_completed_replacement_count': minimax_v33_audit['completed_replacement_count'],
        'targeted_v33_net_completed_increase': minimax_v33_audit['net_completed_increase'],
        'targeted_v33_preserved_completed_count': minimax_v33_audit['preserved_completed_count'],
        'targeted_v34_completed_replacement_count': minimax_v34_audit['completed_replacement_count'],
        'targeted_v34_preserved_completed_count': minimax_v34_audit['preserved_completed_count'],
        'targeted_v35_completed_replacement_count': minimax_v35_audit['completed_replacement_count'],
        'targeted_v35_preserved_completed_count': minimax_v35_audit['preserved_completed_count'],
        'targeted_v36_completed_replacement_count': minimax_v36_audit['completed_replacement_count'],
        'targeted_v37_completed_replacement_count': minimax_v37_audit['completed_replacement_count'],
        'targeted_v37_noncompleted_not_selected': v37_noncompleted,
        'targeted_v38_completed_replacement_count': minimax_v38_audit['completed_replacement_count'],
        'targeted_v38_noncompleted_not_selected': minimax_v38_audit['noncompleted_not_selected'],
        'targeted_v40_completed_replacement_count': minimax_v40_audit['completed_replacement_count'],
        'targeted_v40_noncompleted_not_selected': minimax_v40_audit['noncompleted_not_selected'],
        'targeted_v45_completed_replacement_count': minimax_v45_audit['completed_replacement_count'],
        'targeted_v45_noncompleted_not_selected': minimax_v45_audit['noncompleted_not_selected'],
        'infrastructure_v26_resource_only': not infrastructure_v26_history['selected_for_current'],
        'step_latest_recovery_version': 'T092=v44,T100=v42,T111=v38,T102=v42,T025=v45',
        'step_v24_scope_count': len(step_v24_scope),
        'step_v24_selected_parent_count': len(step_v24_selected),
        'step_v23_historical_parent_count': len(step_v23_historical),
        'quality_hold_parent_count': quality['quality_hold_parent_count'],
        'quality_hold_parent_count_after_review': quality['quality_hold_parent_count_after_review'],
        'quality_hold_registry_parent_count': quality['quality_hold_registry_parent_count'],
        'supplemental_quality_hold_parent_count': quality['supplemental_quality_hold_parent_count'],
        'coverage_quality_hold_parent_count': quality['coverage_quality_hold_parent_count'],
        'sourceproof_quality_hold_parent_count': quality['sourceproof_quality_hold_parent_count'],
        'h11_quality_hold_parent_count': quality['h11_quality_hold_parent_count'],
        'quality_hold_registered_parent_count': quality['quality_hold_registered_parent_count'],
        'event_evidence_hold_parent_count': quality['event_evidence_hold_parent_count'],
        'event_hold_parent_count_after_review': quality['event_hold_parent_count_after_review'],
        'event_released_parent_count': quality['event_released_parent_count'],
        'event_release_actions': quality['event_release_actions'],
        'flagged_rubric_atom_case_count': quality['flagged_rubric_atom_case_count'],
        'flagged_rubric_atom_case_count_after_review': quality['flagged_rubric_atom_case_count_after_review'],
        'rubric_contract_review_registries': quality['rubric_contract_review_registries'],
        'rubric_contract_review_coverage': quality['rubric_contract_review_coverage'],
        'rubric_contract_review_counts': quality['rubric_contract_review_counts'],
        'quality_held_completed_parent_count': quality['quality_held_completed_parent_count'],
        'quality_certified_completed_parent_count': quality['quality_certified_completed_parent_count'],
        'judgment_pair_count': metrics['pairs'], 'judgment_pair_issues': metrics['issues'],
        'resource_output_count': len(resources),
        'resource_calls_by_model': {
            model: row['calls'] for model, row in report['resource_metrics_by_model'].items()},
        'strict_raw': quality['strict_raw'], 'strict_quality_certified': quality['strict_quality_certified'],
        'fresh_v15_selected_parent_count': len(minimax_v15),
        'fresh_v21_selected_parent_count': len(minimax_v21),
        'preserved_completed_during_recovery_count': len(preserved_completed),
        'eligible_new_batch_count': len(discovery['eligible']),
        'unregistered_batch_count': len(discovery['legacy']),
        'deferred_validation_error_count': len(deferred_errors),
        'closure_main_ruling_terminal_state': main_ruling['terminal_state'] if main_ruling else None,
        'prepare_only': prepare_only,
        'output': None if prepare_only else str(write),
        **snapshot,
    }, ensure_ascii=False))


def main(prepare_only=False, output_path=None, *, diagnostic_batch=None,
         diagnostic_manifest=None, require_approved_batch=None):
    canonical = ROOT / GOAL_PROGRESS_NAME
    write = Path(output_path) if output_path is not None else canonical
    write = write.parent.resolve() / write.name
    official = write == canonical
    if write.is_symlink() or (not official and write.resolve() == canonical.resolve()):
        raise ValueError('Refusing to write goal progress through a symlink')
    if write in (ROOT / GOAL_PROGRESS_LOCK, FROZEN_RESOURCE_REPORT) or write.resolve().is_relative_to(
            (ROOT / GOAL_PROGRESS_HISTORY).resolve()):
        raise ValueError('Output cannot overwrite official audit bookkeeping')
    if diagnostic_manifest is not None and diagnostic_batch is None:
        raise ValueError('--diagnostic-manifest requires --diagnostic-batch')
    if diagnostic_batch is not None:
        if output_path is None or official or require_approved_batch is not None:
            raise ValueError('--diagnostic-batch requires an explicit non-official --output '
                             'and cannot be combined with --require-approved-batch')
        output = Path(diagnostic_batch).resolve()
        report = _diagnostic_report(output, diagnostic_manifest)
        manifest = Path(report['audit_engine']['manifest'])
        if write in (manifest, *(output / name for name in
                                 ('progress.json', 'frozen-batch.json', APPROVAL_NAME))):
            raise ValueError('Diagnostic report cannot overwrite a batch input')
        if not prepare_only:
            write_goal_progress(report, write)
        print(json.dumps({
            'mode': 'diagnostic', 'batch': str(output), 'parent_records': len(report['parent_records']),
            'prepare_only': prepare_only, 'output': None if prepare_only else str(write),
        }))
        return
    required = Path(require_approved_batch).resolve() if require_approved_batch is not None else None
    if required is not None and not official:
        raise ValueError('--require-approved-batch requires the official output path')
    if official and not prepare_only:
        if required is None:
            raise ValueError('Writing official goal progress requires --require-approved-batch; '
                             'use --prepare-only or a sandbox --output instead')
        with os.fdopen(os.open(ROOT / GOAL_PROGRESS_LOCK, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600),
                       'r+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _official_audit(prepare_only, write, official, required)
    else:
        _official_audit(prepare_only, write, official, required)


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare-only', action='store_true',
                        help='validate and print the audit summary without writing goal-progress.json')
    parser.add_argument('--output', default=None,
                        help='sandbox report path (default: ROOT/goal-progress.json, which requires approval)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-layer-plan', action='store_true',
                      help='validate the audit layer plan for the configured root without running the audit')
    mode.add_argument('--diagnostic-batch', metavar='RUN_OUTPUT',
                      help='report only this batch without publication approval; requires local --output')
    mode.add_argument('--require-approved-batch', metavar='RUN_OUTPUT',
                      help='required for official writes; this approved batch must pass the audit')
    parser.add_argument('--diagnostic-manifest', metavar='MANIFEST',
                        help='explicit manifest for --diagnostic-batch; must match frozen-batch.json')
    arguments = parser.parse_args()
    try:
        if arguments.check_layer_plan:
            if arguments.prepare_only or arguments.output or arguments.diagnostic_manifest:
                parser.error('--check-layer-plan does not run or write an audit')
            _read_pinned_continuation_parser()
            print(json.dumps({'status': 'LAYER_PLAN_READY', 'root': str(ROOT), 'plan': str(PLAN_PATH)}))
            return
        main(prepare_only=arguments.prepare_only, output_path=arguments.output,
             diagnostic_batch=arguments.diagnostic_batch, diagnostic_manifest=arguments.diagnostic_manifest,
             require_approved_batch=arguments.require_approved_batch)
    except (ValueError, OSError) as error:
        parser.exit(1, f'{parser.prog}: {error}\n')


if __name__ == '__main__':
    cli()
