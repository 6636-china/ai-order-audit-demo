"""Exercise platform snapshot matching and isolation without a model or private records."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from contract_fixture import v7_example
from test_support import TemporaryDirectory
from verify_standalone import package
from PIL import Image


def verify(root):
    db = root / 'platform.sqlite3'
    os.environ.update(AUDIT_DATA_ROOT=str(root / 'data'), DEMO_DB=str(root / 'view.sqlite3'))
    from audit import store, standalone, batch_flow, history_preview
    store.init()
    folder = package(root / 'batch', ['GOOD', 'MOVED', 'CHANGED', 'BAD', 'NONE', 'FAILED', 'TIME'])
    image = folder / '服务图片' / '代办（社区居家）'
    for directory in image.iterdir():
        Image.new('RGB', (32,32), 'blue').save(directory / '结束/sample.png')
    orders, _ = standalone.read_batch(folder, True)
    with closing(sqlite3.connect(db)) as source, source:
        source.executescript(store.SCHEMA)
        for oid, order in orders.items():
            if oid == 'NONE':
                continue
            data = dict(order_no=oid, category=order['category'], start_time=order['start_time'],
                        end_time=order['end_time'], profile_complete=True, photos=[])
            if oid == 'TIME':
                data['end_time'] = '2026-01-01 13:00'
            for stage, phase in [('start','开始'), ('end','结束')]:
                data['photos'].append(dict(stage=stage, file='sample.png',
                                           sha256=batch_flow.file_sha(order['image_paths'][phase][0])))
            old = dict(order, input_row=data, batch_id='platform')
            fp = batch_flow.fingerprint(old, {'model':'fixture'}, prompt_signature='old-prompt')
            source.execute('INSERT INTO settings(key,value) VALUES (?,?)',
                           ('platform:history:' + fp, json.dumps(data)))
            result = v7_example()
            if oid == 'BAD':
                del result['scene_assessment']['photo_ids']
            source.execute("INSERT INTO versions(order_id,version_no,source,status,input_fingerprint,"
                           "result_json,model,prompt_sha) VALUES (?,1,'manual','success',?,?,'fixture','old-prompt')",
                           (oid, fp, json.dumps(result)))
            if oid == 'FAILED':
                source.execute("INSERT INTO versions(order_id,version_no,source,status,input_fingerprint,"
                               "model,prompt_sha) VALUES (?,2,'manual','failed',?,'fixture','old-prompt')", (oid, fp))
    start, end = (image / 'MOVED' / phase / 'sample.png' for phase in ('开始', '结束'))
    a, b = start.read_bytes(), end.read_bytes()
    start.write_bytes(b)
    end.write_bytes(a)
    Image.new('RGB', (32,32), 'yellow').save(image / 'CHANGED/开始/sample.png')
    before = db.read_bytes()
    view = history_preview.load(db, [folder])
    assert view['GOOD']['history_state'] == '已匹配'
    assert not view['GOOD']['address'] and not view['GOOD']['staff']
    assert store.version_latest('GOOD')['result'] == v7_example()
    assert view['NONE']['history_state'] == '无历史记录'
    for oid in ('MOVED','CHANGED','BAD','TIME'):
        assert view[oid]['history_state'] == '未匹配' and store.version_latest(oid) is None
    assert view['FAILED']['history_state'] == '审核失败'
    assert store.version_latest('FAILED')['version_no'] == 2
    assert not store.latest_success_versions().get('FAILED')
    os.environ['LOCALAPPDATA'] = str(root / 'local')
    history_preview.local_reviews(db)
    from audit.worker import material_key
    key = material_key(view['GOOD'])
    assert store.review_upsert('GOOD', '其他问题', 'local test', version_no=1,
                               expected_latest_version_no=1, material_fingerprint=key)
    assert not store.review_upsert('GOOD', '审核通过', '', version_no=1,
                                   expected_latest_version_no=2, material_fingerprint=key)
    uploads = history_preview.local_reviews(db)
    assert store.review_for('GOOD', 1, key)['note'] == 'local test'
    assert store.review_for('GOOD', 1, key + 'new') is None
    assert len(store.review_history_list('GOOD')) == 1
    with closing(store.connect()) as snapshot:
        assert not snapshot.execute('SELECT 1 FROM reviews').fetchone()
    from fastapi import UploadFile
    from io import BytesIO
    assert uploads.is_relative_to(root / 'local')
    standalone.ROOT = uploads
    def upload(ids):
        path = package(root / ids[-1], ids) / '服务订单详情.xlsx'
        file = UploadFile(BytesIO(path.read_bytes()), filename=path.name, size=path.stat().st_size)
        return standalone.publish([file], [], protected=frozenset(view))
    assert upload(['GOOD'])['unchanged'] == 1 and not standalone.scan()
    mixed = upload(['GOOD', 'LOCAL'])
    assert mixed['added'] == mixed['unchanged'] == 1 and not mixed['updated']
    standalone.ROOT = history_preview.local_reviews(db)
    merged = standalone.scan() | view
    assert merged['GOOD'] is view['GOOD'] and not merged['LOCAL']['archived']
    assert db.read_bytes() == before and not sum(store.job_counts().values())
    print('PASS verified preview, stage and content mismatches, V7, failure precedence, source unchanged')


with TemporaryDirectory() as temp:
    verify(Path(temp))
