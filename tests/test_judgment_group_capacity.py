import asyncio
import json
from pathlib import Path
import runpy
from unittest.mock import AsyncMock

import pytest

from app.services.scene_harness import invoke_json


expand = runpy.run_path(str(Path(__file__).with_name('test_scene_payload.py')))['expand']


@pytest.mark.parametrize('compressible', [True, False])
def test_batching_uses_complete_encoded_capacity_and_preserves_all_observations(tmp_path, monkeypatch, compressible):
    (tmp_path / 'source').mkdir()
    (tmp_path / 'source/index.html').write_text('<html>original game</html>')
    request = {'entry': 'index.html', 'frozen_contracts': 'q' * 100_000}
    runtime = []
    for i in range(3):
        row = {'id': f's{i}', 'events': []}
        if compressible:
            row['samples'] = [{'frame_index': k, 'state': {},
                'read_errors': {'phase': 'accessor_not_read'},
                'page_clock': {'time_origin_ms': 1, 'now_ms': k + 0.123456789},
                'capture': {'scope': 'whole_collection_not_individual_frame', 'bounds': [2, 3]},
                'source': 'page_raf_readonly_data_v1'} for k in range(2000)]
        else:
            row['observation'] = 'x' * 400_000
        runtime.append(row)
    (tmp_path / 'request.json').write_text(json.dumps(request))
    raw_runtime = json.dumps(runtime)
    (tmp_path / 'runtime.json').write_text(raw_runtime)
    calls = []

    async def launch(*args, **kwargs):
        output = Path(args[args.index('--output-last-message') + 1])
        class Process:
            pid, returncode = 4321, 0
            async def communicate(self, payload):
                prompt = payload.decode()
                assert len(prompt) <= 950_000
                material = json.loads(prompt[prompt.index('{"request.json":'):])
                ids = material.get('judgment_scope', [r['id'] for r in runtime])
                assert material['request.json'] == request
                assert expand(material) == [r for r in runtime if r['id'] in ids]
                calls.append((ids, len(prompt)))
                output.write_text(json.dumps({'valid': True,
                    'scenarios': [{'id': sid, 'checks': []} for sid in ids]}))
                return b'', b''
        return Process()

    monkeypatch.setattr('app.services.scene_harness.asyncio.create_subprocess_exec', launch)
    monkeypatch.setattr('app.services.scene_harness.reap_model_process',
                        AsyncMock(return_value={'status': 'termination_sent_and_leader_reaped'}))
    monkeypatch.setattr('app.services.scene_harness.shutil.which', lambda _: 'codex')
    result = asyncio.run(invoke_json(tmp_path, 'Judge all independent checks', 'judgment', 'codex+gpt-6-astra', 60))
    assert len(calls) == (1 if compressible else 2)
    assert [r['id'] for r in result['scenarios']] == ['s0', 's1', 's2']
    assert (tmp_path / 'runtime.json').read_text() == raw_runtime
    if not compressible:
        capacity = json.loads((tmp_path / 'judgment-capacity.json').read_text())
        assert [r['scenarios'] for r in capacity['batches']] == [['s0', 's1'], ['s2']]
        assert sorted(r['prompt_chars'] for r in capacity['batches']) == sorted(n for _, n in calls)
