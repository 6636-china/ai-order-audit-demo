"""Explicit local, read-only view of archived platform audit snapshots."""
from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3

from fastapi.responses import PlainTextResponse

from . import audit_core, batch_flow, standalone, store

PHASES = {'start': '开始', 'end': '结束'}
COLUMNS = ('order_id', 'version_no', 'source', 'status', 'input_fingerprint',
           'result_json', 'model', 'prompt_sha', 'photo_counts', 'error', 'created_at', 'finished_at')


def local_reviews(source):
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share')
    folder = base / 'AIOrderAudit' / 'reviews'
    folder.mkdir(parents=True, exist_ok=True)
    key = batch_flow.digest(os.path.normcase(str(source.resolve(strict=True))))
    db = folder / (key[:24] + '.sqlite3')
    if db.exists() and (db.is_symlink() or db.samefile(source) or db.samefile(store.DB)):
        raise ValueError('本地复核库路径冲突')
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(store.REVIEW_SCHEMA)
    store.REVIEW_DB = db
    # Local uploads persist independently of the temporary snapshot and source batches.
    uploads = folder.parent / 'imports' / key[:24] / 'datas'
    uploads.mkdir(parents=True, exist_ok=True)
    return batch_flow.safe(uploads)


async def guard(request, call_next):
    # Never expose manual enqueue, retry, batch or independent queue controls.
    host = request.headers.get('host', '').split(':')[0].lower()
    path = request.url.path
    allowed = (request.method == 'POST' and path == '/api/import') or (
        request.method == 'PUT' and (path == '/api/settings/auto'
                                    or re.fullmatch(r'/api/orders/[A-Za-z0-9_-]{1,80}/review', path)))
    if ((request.method != 'GET' and not (allowed and request.headers.get('x-audit-action') == '1')) or host not in ('127.0.0.1', 'localhost')
            or request.headers.get('sec-fetch-site') in ('cross-site', 'same-site')):
        return PlainTextResponse('历史订单只读，请从本机审单页操作', status_code=403)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
    response.headers['Content-Security-Policy'] = "frame-ancestors 'self'; connect-src 'self'; img-src 'self' data:"
    return response


def _match(source, order, version, directory):
    """Match by stage and file content, then verify the original platform fingerprint."""
    row = source.execute("SELECT value FROM settings WHERE key=?",
                         ('platform:history:' + version['input_fingerprint'],)).fetchone()
    if not row or not version['model'] or not version['prompt_sha']:
        return None
    snapshot = json.loads(row[0])
    snapshot.pop('_preview', None)
    if (snapshot['order_no'] != order['order_id'] or
            snapshot['profile_complete'] != order['elder_profile_complete'] or
            any(snapshot[k] != order[k] for k in ('category', 'start_time', 'end_time'))):
        return None
    available = defaultdict(list)
    for phase, paths in order['image_paths'].items():
        for path in paths:
            available[phase, batch_flow.file_sha(path)].append(path)
    images = {'开始': [], '结束': []}
    for photo in snapshot['photos']:
        phase = PHASES[photo['stage']]
        matches = available[phase, photo['sha256']]
        name = photo['file']
        if not matches or Path(name).is_reserved() or not re.fullmatch(r'[A-Za-z0-9_-]{1,180}\.(?:jpe?g|png|webp|bmp)', name, re.I):
            return None
        dest = directory / phase / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with matches.pop().open('rb') as src, dest.open('xb') as out:
            shutil.copyfileobj(src, out)
        images[phase].append(dest)
    if any(available.values()):
        return None
    frozen = dict(order, image_paths=images, input_row=snapshot, batch_id='platform')
    if not batch_flow.visible(frozen, version):
        return None
    if version['status'] == 'success':
        counts = {phase: len(paths) for phase, paths in images.items()}
        if audit_core.validate_round4(json.loads(version['result_json']), counts, expected_version='audit.v7'):
            return None
    elif version['status'] != 'failed':
        return None
    return frozen


def _stamp(db):
    for suffix in ('-wal', '-journal'):
        side = Path(str(db) + suffix)
        if side.exists() and side.stat().st_size:
            raise ValueError('历史库存在未合并的事务，请使用已关闭并完成写入的历史库副本')
    stat = db.stat()
    return stat.st_size, stat.st_mtime_ns


def load(db, batches):
    """Use a private disposable store. Never open the historical DB for writing."""
    db = db.resolve(strict=True)
    if db == store.DB.resolve():
        raise ValueError('历史库必须与预览临时库分开')
    orders = {}
    for folder in batches:
        batch, _ = standalone.read_batch(folder.resolve(strict=True), archived=True)
        if not batch or orders.keys() & batch.keys():
            raise ValueError('请检查批次是否为空或跨批次存在相同订单编号')
        orders.update(batch)
    stamp = _stamp(db)
    sql = 'SELECT ' + ','.join(COLUMNS) + ' FROM versions WHERE order_id=? ORDER BY version_no DESC LIMIT 1'
    insert = 'INSERT INTO versions (' + ','.join(COLUMNS) + ') VALUES (' + ','.join('?' for _ in COLUMNS) + ')'
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as source, \
            closing(store.connect()) as target, target:
        source.row_factory = sqlite3.Row
        source.execute('PRAGMA query_only=ON')
        target.execute('CREATE TABLE protected(order_id TEXT PRIMARY KEY)')
        target.executemany('INSERT INTO protected VALUES (?)', ((oid,) for oid in orders))
        for i, (oid, order) in enumerate(orders.items()):
            # Never fall back to an older success when the newest review failed or no longer matches.
            row = source.execute(sql, (oid,)).fetchone()
            state = '无历史记录'
            if row:
                version = dict(row)
                try:
                    match = _match(source, order, version, store.DB.parent / 'photos' / str(i))
                except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
                    match = None
                if match:
                    order = match
                    target.execute(insert, tuple(row))
                    state = '已匹配' if version['status'] == 'success' else '审核失败'
                else:
                    state = '未匹配'
            orders[oid] = dict(order, history_state=state, staff='', address='', elder_code='',
                               elder_name=order['elder_name'][:1] + '**' if order['elder_name'] else '')
        if _stamp(db) != stamp:
            raise ValueError('历史库在读取期间发生变更，请重新打开预览')
    return orders
