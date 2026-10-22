"""Batch recovery must preserve source bindings and independently approved audits."""
import asyncio
import json

import pytest

from scripts.audit_rubric_batch import prepare, run
from test_parent_rubric_audit import request, worker
from app.services.rubric_design.parent_audit import audit_parent_rubrics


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


def test_completed_audit_resume_revalidates_approval_and_exact_source(tmp_path):
    path=manifest(tmp_path)
    calls=[]
    async def execute(request,dest,**kwargs):
        calls.append(request)
        return await audit_parent_rubrics(request,dest,model_call=worker(),**kwargs)
    output=tmp_path/'output'
    first=asyncio.run(run(path,output,audit=execute))
    assert first['results'][0]['status']=='REVIEWED_PARENT_AUDIT'
    assert len(calls)==1
    asyncio.run(run(path,output,resume=True,audit=execute))
    assert len(calls)==1
    req=tmp_path/'request.json'
    changed=json.loads(req.read_text())
    changed['task_prompt']+=' Changed source.'
    req.write_text(json.dumps(changed))
    with pytest.raises(ValueError,match='resume input'):
        asyncio.run(run(path,output,resume=True,audit=execute))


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


def test_oserror_isolated_from_other_independent_cp(tmp_path):
    path=manifest(tmp_path)
    data=json.loads(path.read_text())
    data['requests'].append({'task_id':'U005','input':'request.json'})
    path.write_text(json.dumps(data))
    async def execute(request,dest,**kwargs):
        if dest.parent.name=='U003':
            dest.mkdir(parents=True)
            raise OSError('local output unavailable')
        return await audit_parent_rubrics(request,dest,model_call=worker(),**kwargs)
    result=asyncio.run(run(path,tmp_path/'output',audit=execute))
    assert [r['status'] for r in result['results']]==['AUDIT_FAILED','REVIEWED_PARENT_AUDIT']
    assert result['reviewed_requests']==1 and not result['all_audits_reviewed']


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
