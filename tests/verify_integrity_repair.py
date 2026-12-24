from __future__ import annotations

import sqlite3
import sys
import tempfile
import os
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from audit import batch_flow, intake, store


def reset_store(path: Path):
    store.DB = path
    store.init()


def test_legacy_review_migration_keeps_unbound_record(tmp: Path):
    db = tmp / 'legacy.sqlite3'
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE reviews(order_id TEXT PRIMARY KEY,status TEXT NOT NULL,note TEXT NOT NULL,
                             updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE review_history(id INTEGER PRIMARY KEY AUTOINCREMENT,order_id TEXT NOT NULL,
                                    status TEXT NOT NULL,note TEXT NOT NULL,
                                    saved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO reviews(order_id,status,note,updated_at)
        VALUES('SYN-001','需要人工进一步核实','legacy-note','2026-12-15 01:00:00');
        """)
    store.DB = db
    store.init()
    history = store.review_history_list('SYN-001')
    assert history and history[0]['note'] == 'legacy-note'
    assert 'version_no' in history[0] and history[0]['version_no'] is None


def test_review_is_bound_to_version_and_material(tmp: Path):
    reset_store(tmp / 'reviews.sqlite3')
    store.version_add('SYN-001', source='manual', status='success', fingerprint='input-F1',
                      result={'visual_screening_status': '暂未发现明显疑点'})
    saved = store.review_upsert('SYN-001', '审核通过', 'F1', version_no=1, material_fingerprint='material-F1',
                                expected_latest_version_no=1)
    assert saved['version_no'] == 1 and saved['material_fingerprint'] == 'material-F1'
    assert store.review_for('SYN-001', 1, 'material-F1')['note'] == 'F1'
    assert store.review_for('SYN-001', 2, 'material-F2') is None
    store.version_add('SYN-001', source='manual', status='success', fingerprint='input-F2',
                      result={'visual_screening_status': '暂未发现明显疑点'})
    assert store.review_for('SYN-001', 2, 'material-F2') is None
    history = store.review_history_list('SYN-001')
    assert len(history) == 1 and history[0]['material_fingerprint'] == 'material-F1'


def test_review_without_ai_still_binds_material(tmp: Path):
    reset_store(tmp / 'no-ai-review.sqlite3')
    saved=store.review_upsert('SYN-001','需要人工进一步核实','先补档',
                              version_no=None,material_fingerprint='material-F0',
                              expected_latest_version_no=None)
    assert saved and store.review_for('SYN-001',None,'material-F0')
    assert store.review_for('SYN-001',None,'material-F1') is None


def test_atomic_success_rolls_back_version_and_job_together(tmp: Path):
    reset_store(tmp / 'atomic.sqlite3')
    job = store.job_enqueue('SYN-001', 'F1', 'manual')
    claimed = store.job_claim()
    assert job == claimed['id']
    with sqlite3.connect(store.DB) as conn:
        conn.execute("CREATE TRIGGER reject_finish BEFORE UPDATE ON jobs WHEN NEW.state='succeeded' "
                     "BEGIN SELECT RAISE(ABORT,'forced failure'); END")
    try:
        store.job_succeed_with_version(
            job, order_id='SYN-001', source='manual', fingerprint='F1',
            result={'visual_screening_status': '暂未发现明显疑点'}, raw='{}')
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError('injected task-finish failure was not raised')
    assert store.version_count() == 0
    assert store.job_get(job)['state'] == 'running'


def write_book(path: Path, rows):
    book = openpyxl.Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    book.save(path)


def make_archive(folder: Path):
    folder.mkdir(parents=True)
    write_book(folder / batch_flow.ORDERS, [['订单号', '被服务人编码'], ['SYN-001', 'ELDER-1']])
    write_book(folder / batch_flow.PEOPLE, [['用户编码', 'name', '年龄'], ['ELDER-1', '合成人员', 82]])
    photo = folder / batch_flow.PICS / '上门探访' / 'SYN-001' / '开始' / 'start.jpg'
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b'synthetic-photo-start')
    photo = folder / batch_flow.PICS / '上门探访' / 'SYN-001' / '结束' / 'end.jpg'
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b'synthetic-photo-end')


def test_archived_batch_with_record_rejects_changed_photo_and_filename(tmp: Path):
    for changed in ('elder-name','photo-bytes','photo-name','workbook-name','directory-name'):
        processed = tmp / ('processed-'+changed)
        batch = processed / ('batch-'+changed)
        make_archive(batch)
        stamp = batch_flow.manifest(batch)
        records = {batch.name: {'state': 'moved', 'stamp': stamp, 'rows': []}}
        if changed=='elder-name':
            book=openpyxl.load_workbook(batch/batch_flow.PEOPLE)
            book.active['B2']='改名合成记录'
            book.save(batch/batch_flow.PEOPLE)
        elif changed=='photo-bytes':
            (batch/batch_flow.PICS/'上门探访'/'SYN-001'/'结束'/'end.jpg').write_bytes(b'replaced-photo')
        elif changed=='photo-name':
            (batch/batch_flow.PICS/'上门探访'/'SYN-001'/'结束'/'end.jpg').rename(
                batch/batch_flow.PICS/'上门探访'/'SYN-001'/'结束'/'renamed.jpg')
        elif changed=='workbook-name':
            (batch/batch_flow.ORDERS).rename(batch/'orders-renamed.xlsx')
        else:
            (batch/batch_flow.PICS/'上门探访').rename(batch/batch_flow.PICS/'探访服务')
        try:
            batch_flow.historical(processed, records)
        except (ValueError,intake.Problem):
            pass
        else:
            raise AssertionError('archive ledger bypassed after '+changed)


def test_legacy_archive_without_manifest_is_explicitly_unverified(tmp: Path):
    processed=tmp/'legacy-processed'
    batch=processed/'batch-legacy-SYN-001'
    make_archive(batch)
    orders=batch_flow.historical(processed,{batch.name:{'state':'moved','rows':[]}})
    order=orders['SYN-001']
    assert order['archive_integrity_missing'] is True
    old={'status':'success','input_fingerprint':'legacy','source':'initial'}
    assert batch_flow.visible(order,old) is None
    reset_store(tmp/'legacy-reaudit.sqlite3')
    from audit import audit_core
    config={'model':'synthetic'}
    fp=batch_flow.fingerprint(order,config)
    jid=store.job_enqueue('SYN-001',fp,'manual')
    store.job_claim()
    n=store.job_succeed_with_version(jid,order_id='SYN-001',source='manual',fingerprint=fp,
             result={'visual_screening_status':'暂未发现明显疑点'},raw='{}',model=config['model'],
             prompt_sha=audit_core.prompt_sha(order['category']))
    current=store.version_get('SYN-001',n)
    assert batch_flow.visible(order,current)['version_no']==n
    order['image_paths']['结束'][0].write_bytes(b'changed-synthetic')
    assert batch_flow.visible(order,current) is None


def test_people_record_requires_name_and_age():
    try:
        intake.index_people([{'用户编码': 'ELDER-1', 'name': '合成人员', '年龄': ''}])
    except intake.Problem:
        return
    raise AssertionError('incomplete elder record was accepted')


def test_batch_resubmission_inherits_batch_and_stop_tracking(tmp: Path):
    reset_store(tmp/'replacement.sqlite3')
    batch='a'*32
    job_id=store.job_enqueue('SYN-001','F1','manual',review_batch_id=batch,material_id='M1')
    assert job_id
    job=store.job_claim()
    assert job and job['id']==job_id
    record={'fp':'F1','stage':'operator','base':0}
    with sqlite3.connect(store.DB) as conn:
        conn.execute("UPDATE jobs SET state='dispatch_unknown' WHERE id=?",(job_id,))
        conn.execute('INSERT INTO settings(key,value) VALUES (?,?)',
                     ('bridge-recovery:v1:'+str(job_id),__import__('json').dumps(record)))
    new_id=store.resubmit_parked(store.job_get(job_id),record,'F2')
    assert new_id and new_id!=job_id
    assert store.setting_get('user-review-batch:v1:'+str(new_id))==batch
    summary=store.active_review_batches()[0]
    assert summary['review_batch_id']==batch and summary['total']==2 and summary['cancellable']==1
    stopped=store.stop_review_batch(batch)
    assert stopped['stopped_now']==1 and stopped['cancelled']==1 and stopped['finished']==1


def test_direct_retry_needs_proof_after_possible_send(tmp: Path):
    reset_store(tmp/'direct.sqlite3')
    job_id=store.job_enqueue('SYN-001','F1','manual')
    job=store.job_claim()
    assert job and job['id']==job_id
    receipt=tmp/'runs'/'direct'/f'{job_id}-1.body'
    store.direct_prepare(job_id,str(receipt))
    store.direct_attempt_update(job_id,stage='sending')
    store.job_finish(job_id,'dispatch_unknown',message='timeout')
    assert not store.direct_retry(job_id,'')
    assert store.direct_retry(job_id,'核对远端请求日志确认服务端未收到本次请求')
    assert store.job_get(job_id)['state']=='queued'
    assert len(store.jobs_list(limit=10,order_id='SYN-001'))==1


def run():
    root = Path(os.environ.get('AUDIT_TEST_TMPDIR', tempfile.gettempdir())) / 'audit-repair-work'
    root.mkdir(parents=True, exist_ok=True)
    for path in sorted(root.rglob('*'), key=lambda p: len(p.parts), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    test_legacy_review_migration_keeps_unbound_record(root)
    test_review_is_bound_to_version_and_material(root)
    test_review_without_ai_still_binds_material(root)
    test_atomic_success_rolls_back_version_and_job_together(root)
    test_archived_batch_with_record_rejects_changed_photo_and_filename(root)
    test_legacy_archive_without_manifest_is_explicitly_unverified(root)
    test_people_record_requires_name_and_age()
    test_batch_resubmission_inherits_batch_and_stop_tracking(root)
    test_direct_retry_needs_proof_after_possible_send(root)
    print('PASS review binding, archive integrity, atomicity, resubmission, and elder profile checks')


if __name__ == '__main__':
    run()
