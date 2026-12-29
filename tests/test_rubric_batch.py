"""Batch recovery must preserve source bindings and independently approved audits."""
import asyncio
import json

import pytest

from scripts.audit_rubric_batch import prepare, run
from test_parent_rubric_audit import request, worker
from app.services.rubric_design.parent_audit import audit_parent_rubrics
from app.services.scoring import JudgeUnmeasurable


def manifest(tmp_path, duplicate=False):
    req = tmp_path/'request.json'
    req.write_text(json.dumps(request()))
    path = tmp_path/'batch.json'
    rows = [{'task_id':'U003','input':req.name}]
    if duplicate:
        rows *= 2
    path.write_text(json.dumps({'requests':rows}))
    return path


def test_preflight_rejects_duplicate_cp_and_invalid_request_before_remote_calls(tmp_path):
    path=manifest(tmp_path,duplicate=True)
    with pytest.raises(ValueError,match='duplicate'):
        prepare(path)
    path=manifest(tmp_path)
    payload=json.loads(path.read_text())
    payload['requests'][0]['task_id']='../outside'
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError,match='safe task'):
        prepare(path)


@pytest.mark.parametrize('selected_harness', [None, 'codex+gpt-6.1-sol'])
def test_completed_audit_resume_revalidates_approval_and_exact_source(tmp_path, selected_harness):
    path=manifest(tmp_path)
    calls=[]
    options={} if selected_harness is None else {'harness':selected_harness}
    expected_harness=selected_harness or 'codex+gpt-6-astra'
    async def execute(request,dest,**kwargs):
        assert kwargs['harness_id']==expected_harness
        calls.append(request)
        return await audit_parent_rubrics(request,dest,model_call=worker(),**kwargs)
    output=tmp_path/'output'
    first=asyncio.run(run(path,output,audit=execute,**options))
    assert first['results'][0]['status']=='REVIEWED_PARENT_AUDIT'
    assert json.loads((output/'batch-input.json').read_text())['harness']==expected_harness
    assert len(calls)==1
    asyncio.run(run(path,output,resume=True,audit=execute,**options))
    assert len(calls)==1
    req=tmp_path/'request.json'
    changed=json.loads(req.read_text())
    changed['task_prompt']+=' Changed source.'
    req.write_text(json.dumps(changed))
    with pytest.raises(ValueError,match='resume input'):
        asyncio.run(run(path,output,resume=True,audit=execute,**options))


def test_failed_audit_is_retained_and_does_not_count_as_published_or_retry_silently(tmp_path):
    path=manifest(tmp_path)
    calls=[]
    async def fail(request,dest,**kwargs):
        calls.append(request)
        dest.mkdir(parents=True)
        (dest/'diagnostics.json').write_text('{"rejected":true}')
        raise ValueError('independent review refused')
    output=tmp_path/'output'
    first=asyncio.run(run(path,output,audit=fail))
    assert first['results'][0]['status']=='AUDIT_FAILED'
    again=asyncio.run(run(path,output,resume=True,audit=fail))
    assert again['results'][0]['status']=='AUDIT_INCOMPLETE'
    assert len(calls)==1
    assert json.loads((output/'U003/CP01/diagnostics.json').read_text())['rejected']


@pytest.mark.parametrize('failure', [OSError('local output unavailable'),
                                   JudgeUnmeasurable('process_cleanup', 'owned process cleanup failed')])
def test_expected_audit_failure_isolated_from_other_independent_cp(tmp_path, failure):
    path=manifest(tmp_path)
    data=json.loads(path.read_text())
    data['requests'].append({'task_id':'U005','input':'request.json'})
    path.write_text(json.dumps(data))
    async def execute(request,dest,**kwargs):
        if dest.parent.name=='U003':
            dest.mkdir(parents=True)
            raise failure
        return await audit_parent_rubrics(request,dest,model_call=worker(),**kwargs)
    result=asyncio.run(run(path,tmp_path/'output',audit=execute))
    assert [r['status'] for r in result['results']]==['AUDIT_FAILED','REVIEWED_PARENT_AUDIT']
    assert result['reviewed_requests']==1 and not result['all_audits_reviewed']
    assert result['results'][0]['error']==f'{type(failure).__name__}: {failure}'
    assert json.loads((tmp_path/'output/summary.json').read_text())==result


def test_batch_cancellation_propagates_instead_of_becoming_audit_failure(tmp_path):
    path=manifest(tmp_path)
    async def check():
        started=asyncio.Event()
        async def execute(request,dest,**kwargs):
            dest.mkdir(parents=True)
            started.set()
            await asyncio.Event().wait()
        task=asyncio.create_task(run(path,tmp_path/'output',audit=execute))
        try:
            await asyncio.wait_for(started.wait(),1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task,1)
            assert not (tmp_path/'output/summary.json').exists()
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    asyncio.run(check())


@pytest.mark.parametrize('selected_harness', [None, 'codex+gpt-6.1-sol'])
def test_cli_forwards_default_astra_and_explicit_harness(tmp_path, monkeypatch, selected_harness):
    from scripts import audit_rubric_batch as script
    path=manifest(tmp_path)
    async def batch(source,output,**options):
        assert source==path and output==tmp_path/'output'
        assert options['harness']==(selected_harness or 'codex+gpt-6-astra')
        return {'requests':1}
    argv=['audit_rubric_batch.py','--manifest',str(path),'--output',str(tmp_path/'output')]
    if selected_harness is not None:
        argv.extend(['--harness',selected_harness])
    monkeypatch.setattr(script,'run',batch)
    monkeypatch.setattr('sys.argv',argv)
    script.main()


@pytest.mark.parametrize('field',['harness','capabilities','hash'])
def test_resume_rejects_cross_run_and_corrupt_artifacts_without_accepting_them(tmp_path,field):
    path=manifest(tmp_path)
    async def execute(request,dest,**kwargs):
        return await audit_parent_rubrics(request,dest,model_call=worker(),**kwargs)
    output=tmp_path/'output'
    asyncio.run(run(path,output,audit=execute))
    file=output/'U003/CP01/parent-audit.json'
    artifact=json.loads(file.read_text())
    if field=='harness':artifact['harness']='other-harness'
    elif field=='capabilities':artifact['context']['capabilities']['continuous_state']=True
    else:artifact['audit_sha256']='0'*64
    if field!='hash':
        from app.services.rubric_design.service import fingerprint
        artifact['audit_sha256']=fingerprint({k:v for k,v in artifact.items() if k!='audit_sha256'})
    file.write_text(json.dumps(artifact))
    result=asyncio.run(run(path,output,resume=True,audit=execute))
    assert result['results'][0]['status']=='AUDIT_INVALID'
    assert not result['all_audits_reviewed']
