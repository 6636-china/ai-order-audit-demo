"""PR #12 合成端到端恢复验证，不调用外部模型。"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import threading
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

here=Path(__file__).resolve().parent
src=here.parent
sys.path.insert(0,str(src))
from test_support import TemporaryDirectory
import app
import audit_core
import batch_flow
import bridge_recovery
import screening
import store
import worker as worker_mod
import intake
import openpyxl
from PIL import Image
from contract_fixture import v7_example


def result_for(band):
    value=v7_example()
    service=value['service_assessment']
    service.update(level='有明确服务证据' if band=='clear' else '有部分服务线索',
                   basis='按本次照片中的可见服务线索判断',
                   photo_ids=['开始第1张','结束第1张'])
    service['completion'].update(level='无法核验全程',
        basis='静态照片不覆盖全部服务过程',photo_ids=[])
    value['scene_assessment'].update(
        relation_level='无法确认',change_level='缺乏直接对照',
        visual_anchors=[],comparisons=[],
        basis='开始和结束照片没有可比固定锚点。',photo_ids=[])
    review=value['review_summary']
    if band=='limited':
        service.update(level='有部分服务线索',photo_ids=['结束第1张'])
        review.update(status='证据不足',findings=[],
            evidence_gaps=['缺少与本次服务直接关联的可核对线索。'],
            recommendation='请补充本次服务的关联记录。',
            recommendation_reference={'kind':'补充材料','photo_ids':[]})
    elif band=='issue':
        service.update(level='有部分服务线索',photo_ids=['结束第1张'])
        review.update(status='发现疑点，建议人工复核',
            findings=[{'type':'合成可复核矛盾','photo_evidence':['结束第1张'],
                'objective_basis':'结束阶段照片呈现与订单直接冲突的合成事实。','confidence':'中'}],
            evidence_gaps=[],
            recommendation='请核对结束阶段照片与本单约定内容。',
            recommendation_reference={'kind':'照片观察','photo_ids':['结束第1张']})
    else:
        review.update(status='暂未发现明显疑点',findings=[],evidence_gaps=[],
            recommendation='',recommendation_reference=None)
    return value


def make_order(root):
    root.mkdir(parents=True,exist_ok=True)
    start=root/'start.jpg'; end=root/'end.jpg'
    start.write_bytes(b'synthetic-start-image')
    end.write_bytes(b'synthetic-end-image')
    return {
        'order_id':'SYN-001','category':'上门探访（社区居家）','elder_name':'合成人员',
        'elder_age':'82','elder_code':'ELDER-SYN-1','elder_profile_complete':True,
        'elder_profile_state':'已匹配','start_time':'2026-12-15 09:00:00',
        'end_time':'2026-12-15 09:30:00','address':'合成地址','staff':'SYN-STAFF',
        'image_paths':{'开始':[start],'结束':[end]},'photos_ready':True,'complete':True,
        'folder':str(root),'batch_id':None,'archived':False,
    }


def write_book(path,headers,row):
    book=openpyxl.Workbook()
    sheet=book.active
    sheet.append(headers)
    sheet.append(row)
    book.save(path)
    book.close()


def import_synthetic_batch(root, *, with_end=True, complete_elder=True):
    folder=root/'batch-SYN-001'
    folder.mkdir(parents=True,exist_ok=True)
    photos=folder/batch_flow.PICS/'上门探访（社区居家）'/'SYN-001'
    write_book(folder/batch_flow.ORDERS,
               ['订单号','被服务人编码','服务开始时间','服务结束时间','服务地址','执行人编码'],
               ['SYN-001','ELDER-SYN-1','2026-12-15 09:00:00','2026-12-15 09:30:00','合成地址','SYN-STAFF'])
    age=82 if complete_elder else ''
    write_book(folder/batch_flow.PEOPLE,['用户编码','name','年龄'],['ELDER-SYN-1','合成人员',age])
    for phase in ('开始','结束'):
        if phase=='结束' and not with_end:
            continue
        image=photos/phase/'01.png'
        image.parent.mkdir(parents=True,exist_ok=True)
        Image.new('RGB',(8,8),(20,30,40)).save(image)
    orders,_=batch_flow.package(folder,False)
    return orders['SYN-001']


def run_one(worker, order, config, result):
    fingerprint=batch_flow.fingerprint(order,config)
    jid=store.job_enqueue(order['order_id'],fingerprint,'manual')
    assert jid is not None
    assert store.job_enqueue(order['order_id'],fingerprint,'manual') is None
    job=store.job_claim()
    assert job and job['id']==jid
    worker.run_model=lambda _order,_start,_end,_config,job_id=None:(result,json.dumps(result,ensure_ascii=False),{})
    worker.execute(job,config)
    return store.job_get(jid),store.version_latest(order['order_id'])


def test_order_to_dashboard_review_and_reaudit(root):
    config={'model':'SYNTH-MOCK','executor':'direct','api_url':'http://127.0.0.1:9/v1/chat/completions',
            'api_key_env':'MOCK_KEY','request_timeout':1,'max_tokens':100,'quiet_seconds':0}
    audit_core.load_config=lambda:config
    audit_core.api_key=lambda _config:'mock-key'
    store.DB=root/'reviews.sqlite3'
    store.init()
    order=import_synthetic_batch(root/'import')
    orders={order['order_id']:order}
    app.current_orders=lambda:orders
    app.refresh_orders=lambda:orders
    app._worker=None
    worker=worker_mod.AuditWorker(lambda:orders,lambda:orders)
    job,version=run_one(worker,order,config,result_for('clear'))
    assert job['state']=='succeeded' and version['version_no']==1
    row=app.list_orders()[0]
    assert row['display_band']=='clear' and row['visual_status']=='暂未发现明显疑点'
    detail=app.detail('SYN-001')
    assert detail['screening']['display_band']=='clear' and detail['version']['version_no']==1
    counts,_=app._overview()
    assert counts['audited']==1 and counts['pending_review']==1

    saved=app.save_review('SYN-001',app.ReviewInput(
        status='审核通过',note='首次复核 F1',version_no=1,expected_latest_version_no=1,
        material_fingerprint=detail['material_fingerprint']))
    assert saved['review']['version_no']==1
    assert app.detail('SYN-001')['review']['note']=='首次复核 F1'
    stale=detail
    order['image_paths']['结束'][0].write_bytes(b'synthetic-end-image-F2')
    try:
        app.save_review('SYN-001',app.ReviewInput(
            status='审核通过',note='旧页面',version_no=1,expected_latest_version_no=1,
            material_fingerprint=stale['material_fingerprint']))
    except app.HTTPException as exc:
        assert exc.status_code==409
    else:
        raise AssertionError('stale F1 review was saved against F2')
    assert app.list_orders()[0]['review'] is None
    assert app.list_orders()[0]['has_historical_review']
    assert app.detail('SYN-001')['has_historical_review']
    counts,_=app._overview()
    assert counts['pending_review']==1

    job,version=run_one(worker,order,config,result_for('limited'))
    assert job['state']=='succeeded' and version['version_no']==2
    row=app.list_orders()[0]
    detail=app.detail('SYN-001')
    counts,grouped=app._overview()
    assert row['display_band']=='limited' and detail['screening']['display_band']=='limited'
    assert grouped.values['证据不足']==1 and counts['pending_review']==1
    assert detail['review'] is None and detail['version']['result']['review_summary']['status']=='证据不足'

    save=app.save_review('SYN-001',app.ReviewInput(
        status='需要补充材料',note='F2 复核备注',version_no=2,expected_latest_version_no=2,
        material_fingerprint=detail['material_fingerprint']))
    assert save['review']['version_no']==2
    refreshed=app.detail('SYN-001')
    assert refreshed['review']['note']=='F2 复核备注'
    history=app.review_history('SYN-001')
    assert len(history)==2 and history[0]['is_current'] and not history[1]['is_current']
    assert history[1]['version_no']==1

    partial=result_for('limited')
    partial['service_assessment']['completion']['photo_ids']=[]
    assert not audit_core.validate_round4(partial,{'开始':1,'结束':1},aligned=True)

    issue=result_for('issue')
    job,version=run_one(worker,order,config,issue)
    assert version['version_no']==3
    row=app.list_orders()[0]
    detail=app.detail('SYN-001')
    counts,grouped=app._overview()
    assert row['display_band']=='issue' and detail['screening']['display_band']=='issue'
    assert grouped.values['有明确疑点']==1 and counts['pending_review']==1

    before=store.version_count()
    fingerprint=batch_flow.fingerprint(order,config)
    jid=store.job_enqueue('SYN-001',fingerprint,'manual')
    job=store.job_claim()
    def changes_material_during_call(_order,_start,_end,_config,job_id=None):
        order['image_paths']['结束'][0].write_bytes(b'changed-during-synthetic-call')
        return issue,json.dumps(issue,ensure_ascii=False),{}
    worker.run_model=changes_material_during_call
    worker.execute(job,config)
    assert store.job_get(jid)['state']=='failed'
    assert store.version_count()==before

    no_end=dict(order,photos_ready=False,complete=True,image_paths={'开始':order['image_paths']['开始'],'结束':[]})
    orders['SYN-001']=no_end
    job_id=store.job_enqueue('SYN-001',batch_flow.fingerprint(no_end,config),'manual')
    claimed=store.job_claim()
    worker.execute(claimed,config)
    latest=store.version_latest('SYN-001')
    assert latest['status']=='insufficient' and store.job_get(job_id)['state']=='waiting_material'
    assert app.list_orders()[0]['audit_state']=='等待材料'
    assert app.list_orders()[0]['display_band'] is None

    no_elder=dict(order,elder_profile_complete=False,elder_profile_state='等待补档')
    orders['SYN-001']=no_elder
    queued=app.enqueue('SYN-001','manual')
    assert not queued['queued'] and '档案' in queued['message']
    assert app.list_orders()[0]['audit_state']=='等待补档'
    assert app.list_orders()[0]['display_band'] is None


def test_direct_transport_and_local_receipt_recovery(root):
    config={'model':'SYNTH-MOCK','executor':'direct','api_url':'http://127.0.0.1:9/v1/chat/completions',
            'api_key_env':'MOCK_KEY','request_timeout':1,'max_tokens':100}
    audit_core.load_config=lambda:config
    audit_core.api_key=lambda _config:'mock-key'
    store.DB=root/'direct.sqlite3'
    store.init()
    order=make_order(root/'direct-photos')
    orders={'SYN-001':order}
    app.current_orders=lambda:orders
    app.refresh_orders=lambda:orders
    worker=worker_mod.AuditWorker(lambda:orders,lambda:orders)
    original_runs=worker_mod.RUNS
    worker_mod.RUNS=root/'worker-runs'
    original_call=audit_core.call_api

    for refusal in (ConnectionRefusedError('synthetic refused'),
                    URLError(ConnectionRefusedError('synthetic refused'))):
        phases=[]
        with patch.object(audit_core,'urlopen',side_effect=refusal):
            try:
                audit_core.call_api(config,'mock','synthetic prompt','SYN-001',
                                    order['image_paths']['开始'],order['image_paths']['结束'],
                                    category=order['category'],on_stage=phases.append)
            except audit_core.RequestNotSentError:
                pass
            else:
                raise AssertionError('connection refusal was not classified as proven not-sent')
        assert phases==['prepared','sending']

    def no_send(*args,**kwargs):
        raise audit_core.RequestNotSentError('合成：连接未建立')
    audit_core.call_api=no_send
    bridge_recovery.OWNER.active=True
    try:
        fp=batch_flow.fingerprint(order,config)
        jid=store.job_enqueue('SYN-001',fp,'manual')
        job=store.job_claim()
        try:
            worker.execute(job,config)
        finally:
            bridge_recovery.OWNER.active=False
        assert store.job_get(jid)['state']=='failed'
        assert store.direct_attempt(jid)['stage']=='not_sent'
        assert store.jobs_list(order_id='SYN-001')[0]['direct_retry']
        assert store.version_latest('SYN-001') is None
        assert store.direct_retry(jid)

        def timeout(*args,**kwargs):
            kwargs['on_stage']('prepared')
            kwargs['on_stage']('sending')
            raise TimeoutError('synthetic read timeout')
        audit_core.call_api=timeout
        bridge_recovery.OWNER.active=True
        job=store.job_claim()
        try:
            worker.execute(job,config)
        finally:
            bridge_recovery.OWNER.active=False
        assert store.job_get(jid)['state']=='dispatch_unknown'
        assert store.direct_attempt(jid)['stage']=='sending'
        assert store.version_latest('SYN-001') is None
        assert not store.direct_retry(jid)
        assert store.direct_retry(jid,'已查 GB10 接入日志，确认服务端未收到该请求')
        assert store.job_get(jid)['state']=='queued'

        result=result_for('clear')
        api_body=json.dumps({'choices':[{'message':{'content':json.dumps(result,ensure_ascii=False)}}],
                             'usage':{'total_tokens':4}},ensure_ascii=False).encode()
        bridge_recovery.OWNER.active=True
        job=store.job_claim()
        receipt=root/'runs'/'direct'/f'{jid}-3.body'
        record=store.direct_prepare(jid,str(receipt))
        receipt.parent.mkdir(parents=True,exist_ok=True)
        receipt.write_bytes(api_body)
        store.direct_attempt_update(jid,stage='response_received',
                                    response_sha256=hashlib.sha256(api_body).hexdigest())
        conn=sqlite3.connect(store.DB)
        try:
            conn.execute("CREATE TRIGGER fail_success BEFORE UPDATE ON jobs WHEN NEW.state='succeeded' "
                         "BEGIN SELECT RAISE(ABORT,'injected sqlite failure'); END")
        finally:
            conn.close()
        try:
            worker.execute(job,config)
        finally:
            bridge_recovery.OWNER.active=False
        assert store.job_get(jid)['state']=='running' and store.version_latest('SYN-001') is None
        bridge_recovery.OWNER.active=True
        try:
            assert bridge_recovery.lane_ready()
        finally:
            bridge_recovery.OWNER.active=False
        assert store.job_get(jid)['state']=='queued'
        conn=sqlite3.connect(store.DB)
        try:
            conn.execute('DROP TRIGGER fail_success')
        finally:
            conn.close()
        bridge_recovery.OWNER.active=True
        try:
            worker.execute(store.job_claim(),config)
        finally:
            bridge_recovery.OWNER.active=False
        assert store.job_get(jid)['state']=='succeeded'
        assert store.version_count()==1

        # A recovered body is parsed locally; the worker does not call the model again.
        restore_id=store.job_enqueue('SYN-001',batch_flow.fingerprint(order,config),'manual')
        restore_job=store.job_claim()
        restore_path=worker_mod.RUNS/'direct'/f'{restore_id}-1.body'
        store.direct_prepare(restore_id,str(restore_path))
        store.direct_attempt_update(restore_id,stage='sending')
        store.job_finish(restore_id,'dispatch_unknown',message='response interrupted')
        valid_result=result_for('clear')
        recovered_body=json.dumps({'choices':[{'message':{'content':json.dumps(valid_result,ensure_ascii=False)}}],
                                   'usage':{'total_tokens':5}},ensure_ascii=False)
        assert worker_mod.restore_direct_receipt(
            restore_id,recovered_body,'核对 GB10 日志确认这是 SYN-001 对应的原始响应')
        assert store.job_get(restore_id)['state']=='queued'
        bridge_recovery.OWNER.active=True
        try:
            worker.execute(store.job_claim(),config)
        finally:
            bridge_recovery.OWNER.active=False
        assert store.job_get(restore_id)['state']=='succeeded' and store.version_count()==2

        close_id=store.job_enqueue('SYN-001',batch_flow.fingerprint(order,config),'manual')
        store.job_claim()
        close_path=worker_mod.RUNS/'direct'/f'{close_id}-1.body'
        store.direct_prepare(close_id,str(close_path))
        store.direct_attempt_update(close_id,stage='sending')
        store.job_finish(close_id,'dispatch_unknown',message='response missing')
        assert store.direct_close_unknown(close_id,'经核实原始回执无法取回，关闭为无结论任务')
        assert store.job_get(close_id)['state']=='failed' and store.job_get(close_id)['version_no'] is None
    finally:
        audit_core.call_api=original_call
        bridge_recovery.OWNER.active=False
        worker_mod.RUNS=original_runs


def test_bad_direct_and_rdterm_receipts_are_definitive(root):
    config={'model':'SYNTH-MOCK','executor':'direct','api_url':'http://127.0.0.1:9/v1/chat/completions',
            'api_key_env':'MOCK_KEY','request_timeout':1,'max_tokens':100}
    audit_core.load_config=lambda:config
    store.DB=root/'bad-receipts.sqlite3'
    store.init()
    order=make_order(root/'bad-photos')
    orders={'SYN-001':order}
    worker=worker_mod.AuditWorker(lambda:orders,lambda:orders)
    original_runs=worker_mod.RUNS
    worker_mod.RUNS=root/'worker-runs'
    body=b'{ malformed receipt'
    def bad_json(*args,**kwargs):
        kwargs['on_stage']('prepared');kwargs['on_stage']('sending');kwargs['on_response'](body)
        error=ValueError('bad model json')
        error.raw_text=body.decode('utf-8','replace')
        raise error
    original=audit_core.call_api
    audit_core.api_key=lambda _config:'mock'
    audit_core.call_api=bad_json
    bridge_recovery.OWNER.active=True
    try:
        jid=store.job_enqueue('SYN-001',batch_flow.fingerprint(order,config),'manual')
        worker.execute(store.job_claim(),config)
    finally:
        bridge_recovery.OWNER.active=False
        audit_core.call_api=original
        worker_mod.RUNS=original_runs
    assert store.job_get(jid)['state']=='failed'
    failed=store.version_latest('SYN-001')
    assert failed['status']=='failed' and failed['raw_text']=='{ malformed receipt'

    folder=root/'received';folder.mkdir()
    path=folder/'result.json'
    counts={'开始':1,'结束':1}
    wrapper={'task_id':'synthetic-task','status':'success','result':result_for('clear'),
             'raw':json.dumps(result_for('clear'),ensure_ascii=False),'usage':{}}
    for data in (b'{',json.dumps({'task_id':'synthetic-task','status':'success'}).encode()):
        path.write_bytes(data)
        try:
            bridge_recovery.validated(path,'synthetic-task',counts,aligned=True)
        except bridge_recovery.ReceiptRejected as exc:
            assert exc.raw_text
        else:
            raise AssertionError('bad remote receipt was not classified as received-invalid')
    path.write_text(json.dumps(wrapper,ensure_ascii=False),encoding='utf-8')
    valid=bridge_recovery.validated(path,'synthetic-task',counts,aligned=True)
    assert valid['status']=='success'

    bad_order=dict(order,order_id='SYN-RDTERM-001')
    jid=store.job_enqueue(bad_order['order_id'],'RDTERM-FP','manual')
    job=store.job_claim()
    assert job and job['id']==jid
    rec={'task':'a'*32,'fp':'RDTERM-FP','oid':bad_order['order_id'],'route':'synthetic',
         'bundle':'synthetic','tries':0,'stage':'operator','due':0,'base':0}
    conn=sqlite3.connect(store.DB)
    try:
        conn.execute('INSERT INTO settings(key,value) VALUES (?,?)',
                     (bridge_recovery.PREFIX+str(jid),json.dumps(rec)))
        conn.commit()
    finally:
        conn.close()
    assert json.loads(store.setting_get(bridge_recovery.PREFIX+str(jid)))==rec
    folder=root/'rdterm-task';folder.mkdir()
    (folder/'result.json').write_bytes(b'{ broken remote wrapper')
    rejected=bridge_recovery.ReceiptRejected('远端已返回坏 JSON','{ broken remote wrapper')
    with patch.object(bridge_recovery,'_bound_input',return_value=(folder,'signature')):
        bridge_recovery.reject(job,rec,config,root/'runs',bad_order,rejected)
    assert store.job_get(jid)['state']=='failed'
    failed=store.version_latest(bad_order['order_id'])
    assert failed['status']=='failed' and failed['raw_text']=='{ broken remote wrapper'


def test_batch_stop_and_claim_race_for_syn001(root):
    store.DB=root/'batch-race.sqlite3'
    store.init()
    for iteration in range(8):
        batch=f'{iteration+1:032x}'
        jid=store.job_enqueue('SYN-001',f'RACE-{iteration}','manual',
                              review_batch_id=batch,material_id=f'MATERIAL-{iteration}')
        assert jid
        gate=threading.Barrier(3)
        outcome={}
        def claim():
            gate.wait()
            outcome['claim']=store.job_claim()
        def stop():
            gate.wait()
            outcome['stop']=store.stop_review_batch(batch)
        claimant=threading.Thread(target=claim)
        stopper=threading.Thread(target=stop)
        claimant.start();stopper.start();gate.wait()
        claimant.join();stopper.join()
        state=store.job_get(jid)['state']
        assert state in ('cancelled','running')
        if state=='cancelled':
            assert outcome['claim'] is None and outcome['stop']['stopped_now']==1
        else:
            assert outcome['claim']['id']==jid and outcome['stop']['stopped_now']==0
            store.job_finish(jid,'succeeded',message='synthetic race completed')
    assert store.job_counts().get('queued',0)==0


def test_rdterm_zero_byte_timeout_requeues_same_syn001_job(root):
    store.DB=root/'rdterm-retry.sqlite3'
    store.init()
    jid=store.job_enqueue('SYN-001','RDTERM-FP','manual')
    job=store.job_claim()
    assert job and job['id']==jid
    tid='b'*32
    folder=root/'runs'/tid
    folder.mkdir(parents=True)
    bundle=folder/'bundle.zip'
    bundle.write_bytes(b'synthetic task bundle')
    config={'api_url':'http://mock.invalid','bridge':{
        'enabled':True,'device':'SYNTH-DEVICE','remote_dir':'/synthetic/jobs'}}
    send_state={
        'status':'failed','written_bytes':0,'next_chunk_index':0,
        'total_size':bundle.stat().st_size,'source_sha256':batch_flow.file_sha(bundle),
        'source':str(bundle),'device':'SYNTH-DEVICE',
        'remote_dest':f'/synthetic/jobs/{tid}/bundle.zip',
        'error':'rdterm: The relay connection closed.',
    }
    (folder/'send_state.json').write_text(json.dumps(send_state),encoding='utf-8')
    record={'task':tid,'fp':'RDTERM-FP','oid':'SYN-001','bundle':batch_flow.file_sha(bundle),
            'tries':0,'stage':'operator','base':0}
    job=store.job_get(jid)
    store.job_finish(jid,'dispatch_unknown',message='zero-byte send')
    job=store.job_get(jid)
    store.setting_set(bridge_recovery.PREFIX+str(jid),json.dumps(record))
    assert bridge_recovery.retry_zero(job,record,folder,config) is None
    assert store.job_get(jid)['state']=='queued'
    assert len(store.jobs_list(limit=10,order_id='SYN-001'))==1
    assert store.version_count()==0


def run():
    with TemporaryDirectory(prefix='pr12-e2e-') as name:
        root=Path(name)
        test_order_to_dashboard_review_and_reaudit(root/'flow')
        test_direct_transport_and_local_receipt_recovery(root/'direct')
        test_bad_direct_and_rdterm_receipts_are_definitive(root/'receipts')
        test_batch_stop_and_claim_race_for_syn001(root/'concurrency')
        test_rdterm_zero_byte_timeout_requeues_same_syn001_job(root/'rdterm-retry')
    print('PASS SYN-001 import, AI/review consistency, F1→F2 invalidation, incomplete-material holds, direct timeout recovery, atomic DB rollback, RDTERM receipt classification/retry, and batch-stop race')


if __name__=='__main__':
    run()
