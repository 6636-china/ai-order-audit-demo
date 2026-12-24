from pathlib import Path
from contextlib import closing
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit import store


with tempfile.TemporaryDirectory(prefix='audit-delete-') as tmp:
    store.DB = Path(tmp) / 'isolated.sqlite3'
    store.init()

    store.version_add('SYN-DEL', source='manual', status='success', fingerprint='fp-1',
                      result={'visual_screening_status': '暂未发现明显疑点'}, raw='{}')
    assert store.review_upsert('SYN-DEL', '审核通过', '合成复核', version_no=1,
                               material_fingerprint='fp-1', expected_latest_version_no=1)
    queued = store.job_enqueue('SYN-DEL', 'fp-2', 'manual')
    assert queued
    with closing(store.connect()) as conn, conn:
        running = conn.execute(
            "INSERT INTO jobs(order_id,input_fingerprint,reason,state,started_at) "
            "VALUES('SYN-DEL','fp-3','manual','running',CURRENT_TIMESTAMP)"
        ).lastrowid
        done = conn.execute(
            "INSERT INTO jobs(order_id,input_fingerprint,reason,state,finished_at) "
            "VALUES('SYN-DEL','fp-4','manual','succeeded',CURRENT_TIMESTAMP)"
        ).lastrowid

    result = store.soft_delete_order('SYN-DEL')
    assert result and result['cancelled_jobs'] == 1
    assert store.deleted_order_ids() == {'SYN-DEL'}
    assert store.job_get(queued)['state'] == 'cancelled'
    assert store.job_get(running)['state'] == 'running'
    assert store.job_get(done)['state'] == 'succeeded'
    assert store.latest_versions()['SYN-DEL']['version_no'] == 1
    assert store.review_get('SYN-DEL')['note'] == '合成复核'
    assert store.job_enqueue('SYN-DEL', 'fp-5', 'manual') is None
    assert store.restore_deleted_order('SYN-DEL')
    assert not store.deleted_order_ids()
    assert store.job_cancel_queued(running) is None
    print('PASS soft delete, retained history, queued-only cancellation, restore, enqueue guard')
