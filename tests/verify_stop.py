"""Offline tests only. Do not start the application or submit real audits."""
import os,sys,sqlite3,tempfile,threading,json,importlib
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
stage=Path(__file__).resolve().parent
app=stage.parent
from test_support import TemporaryDirectory

sys.path[:0]=[str(app)]

with TemporaryDirectory(dir=stage,prefix='.offline-cancel-') as tmp:
    root=Path(tmp)
    os.environ['DEMO_DB']=str(root/'test.sqlite3')
    import app as api
    from audit import store, worker, batch_flow
    assert store.DB==root/'test.sqlite3'
    store.init()
    pause_id=store.job_enqueue('PAUSE-SYN','fp-pause','manual')
    assert store.queue_pause_set(True)['paused']
    assert store.job_claim() is None
    assert store.job_get(pause_id)['state']=='queued'
    assert not store.queue_pause_set(False)['paused']
    assert store.job_claim()['id']==pause_id
    store.job_finish(pause_id,'cancelled',message='synthetic cleanup')
    with closing(store.connect()) as conn, conn:
        conn.execute('DELETE FROM jobs WHERE id=?',(pause_id,))
    routes=api.app.openapi()['paths']
    assert 'post' in routes['/api/audit/review-batches/{review_batch_id}/stop'] and 'get' in routes['/api/audit/review-batches']
    assert 'get' in routes['/api/home-summary'] and 'post' in routes['/api/audit/review-selected']
    assert 'post' in routes['/api/orders/{order_id}/audit']
    store.init()
    data={}
    def new_order(oid):
        p=root/(oid+'.synthetic')
        p.write_bytes(('mock_'+oid).encode())
        return dict(order_id=oid,archived=True,category='synthetic',photos_ready=True,batch_id='source_batch_not_selection',
          image_paths={'开始':[p],'结束':[p]},input_row='fixed')
    data={str(i):new_order(str(i)) for i in range(15)}
    config={'model':'mock'}
    def select(ids):
        values={oid:api.selection_token(data[oid],batch_flow.fingerprint(data[oid],config),store.review_cursors([oid])[oid]) for oid in ids}
        return api.SelectedReview(selection=values)
    def states():return {j['order_id']:j for j in store.jobs_list(200)}
    def not_found(key):
        try:api.stop_selected(key)
        except api.HTTPException as e:assert e.status_code==404
        else:raise AssertionError('unknown group accepted')
    with patch.object(api,'refresh_orders',lambda:data),patch.object(api,'current_orders',lambda:data),patch.object(api,'review_channel_ready',lambda _:True),patch.object(api.audit_core,'load_config',lambda:config):
        assert not api.review_batches()['batches']
        not_found('source_batch_not_selection');not_found('a'*32)
        store.setting_set('auto_enabled','1')
        store.version_add('6',source='manual',status='success',fingerprint='saved',model='mock',prompt_sha='old',result={})
        store.review_upsert('6','需要补充材料','saved',version_no=1,
                            material_fingerprint='material-6',expected_latest_version_no=1)
        saved=store.version_latest('6'),store.review_get('6')
        original=select(list(data)[:9])
        x=api.review_selected(original);gid=x['review_batch_id']
        assert x['queued']==9 and len(gid)==32 and not x['skipped']
        assert api.review_selected(original)['queued']==0
        alt=api.review_selected(select(['9','10']))['review_batch_id']
        assert gid!=alt and len(api.review_batches()['batches'])==2
        j=states()
        lone=api.audit_one('11')['job_id']
        unbound=store.job_enqueue('old','fp','manual')
        active=store.job_claim()
        assert active['order_id']=='0'
        for oid,status in [('1','dispatch_unknown'),('2','return_pending'),('3','waiting_material'),('4','succeeded')]:
            store.job_finish(j[oid]['id'],status)
        store.setting_set('bridge-recovery:v1:'+str(j['5']['id']),'{"stage":"retry"}')
        before=states()
        # Several clicks cannot stop a job twice, even when another batch shares the same source folder.
        with ThreadPoolExecutor(max_workers=4) as pool: outcomes=list(pool.map(lambda _:api.stop_selected(gid),range(4)))
        after=states()
        assert sorted(item['stopped_now'] for item in outcomes)==[0,0,0,3]
        assert outcomes[0]['processing']==4 and outcomes[0]['cancelled']==3 and outcomes[0]['finished']==2
        assert all(after[k]==before[k] for k in before if k not in ('6','7','8'))
        assert all(after[k]['state']=='cancelled' and after[k]['started_at'] is None and after[k]['finished_at'] for k in ('6','7','8'))
        assert (store.version_latest('6'),store.review_get('6'))==saved
        assert store.job_get(lone)['state']==store.job_get(unbound)['state']=='queued'
        assert store.setting_get('auto_enabled')=='1'
        assert not store.job_enqueue('late','fp','manual',review_batch_id=gid,material_id='0'*64)
        assert api.stop_selected(alt)['stopped_now']==2
        assert len(api.review_batches()['batches'])==1
        assert store.job_counts()['cancelled']==5
        store.jobs_archive_completed()
        assert len([r for r in store.archived_jobs_list(100) if r['state']=='cancelled'])==5
        assert not api.stop_selected(alt)['stopped_now']
        importlib.reload(store)
        assert api.stop_selected(gid)['cancelled']==3
        assert not api.review_selected(original)['queued']
        assert api.review_selected(select(['6']))['queued']==1
        assert api.audit_one('7')['queued']
        # Same material cannot be silently scheduled, even after a model/prompt revision. New bytes can.
        obj=data['8'];obj['archived']=False
        auto=worker.AuditWorker(lambda:{'8':obj},lambda:{'8':obj})
        with patch.object(batch_flow,'reconcile',lambda _:None),patch.object(worker,'reset_scan',lambda *_:False):
            auto.scan({'model':'changed','quiet_seconds':0})
            assert '8' not in states()
            obj['image_paths']['开始'][0].write_bytes(b'real-material-revision')
            auto.scan({'model':'changed','quiet_seconds':0})
            assert states()['8']['state']=='queued' and states()['8']['reason']=='auto'
        print('Mixed states, unrelated groups, stale selection, double stop, archive/restart, manual restart, auto suppression and new material PASS')
        # Race the same SQLite job with an independent connection taking the exact claim lock.
        for n in range(24):
            oid='race'+str(n)
            data[oid]=new_order(oid)
            group=api.review_selected(select([oid]))['review_batch_id'];job=states()[oid]['id']
            barrier=threading.Barrier(2)
            def claim():
                barrier.wait()
                with closing(sqlite3.connect(store.DB,timeout=15)) as c,c:
                    c.execute('BEGIN IMMEDIATE')
                    return c.execute("UPDATE jobs SET state='running',started_at=CURRENT_TIMESTAMP WHERE id=? AND state='queued'",(job,)).rowcount
            def cancel():
                barrier.wait()
                return api.stop_selected(group)['stopped_now']
            with ThreadPoolExecutor(max_workers=2) as ex:
                f=ex.submit(claim);g=ex.submit(cancel)
                claimed,stopped=f.result(),g.result()
            assert claimed+stopped==1
            final=store.job_get(job)
            assert (final['state'],bool(final['started_at']))==(('running',True) if claimed else ('cancelled',False))
        print('24 concurrent SQLite claim / stop races PASS; no loss or double stop')
