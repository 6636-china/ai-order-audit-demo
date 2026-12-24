"""隔离演示实例，核对首次加载、重审与重启后的审次。"""
from pathlib import Path
import sys, socket, time
from unittest.mock import patch
from test_support import TemporaryDirectory

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from archive.demo import offline_demo


def forbidden(*args, **kwargs):
    raise AssertionError('演示过程触发了外部调用')


async def verify(root):
    api = offline_demo.create_demo(root)
    import app
    from audit import store, audit_core
    assert store.DB.parent == root
    with patch.object(audit_core,'api_reachable',forbidden), patch.object(audit_core,'call_api',forbidden):
        async with api.router.lifespan_context(api):
            rows = app.list_orders()
            assert {row['category'] for row in rows} == set(audit_core.SERVICE_NAMES)
            assert len(rows)==12 and {r['display_band'] for r in rows}=={'issue','limited','clear'}
            assert app.stats()['audited']==12 and app.system_status()['offline_demo']
            for row in rows:
                detail=app.detail(row['order_id'])
                assert detail['screening']['recipe']=='R3-统一'
                assert detail['version']['prompt_sha']==audit_core.prompt_sha(row['category'])
                assert detail['version']['raw_text'] and detail['screening']['display_band']==row['display_band']
            oid='SYN-001'
            d=app.detail(oid)
            app.save_review(oid,app.ReviewInput(status='审核通过',note='演示备注',version_no=1,
                            expected_latest_version_no=1,material_fingerprint=d['material_fingerprint']))
            assert app.detail(oid)['review']['note']=='演示备注'
            jid=app.audit_one(oid)['job_id']
            for _ in range(100):
                if store.job_get(jid)['state']=='succeeded':
                    break
                time.sleep(.05)
            assert store.job_get(jid)['state']=='succeeded'
            assert app.detail(oid)['review'] is None and app.review_history(oid)[0]['note']=='演示备注'
        async with api.router.lifespan_context(api):
            assert store.version_count()==13 and app.stats()['audited']==12
            assert app.detail(oid)['version']['version_no']==2
            assert app.detail(oid,1)['viewing_history']
    print('PASS 12 R3 demo categories, offline queue, manual history, restart')


if __name__=='__main__':
    import asyncio
    with TemporaryDirectory() as name, patch.object(socket,'create_connection',forbidden):
        asyncio.run(verify(Path(name)))
