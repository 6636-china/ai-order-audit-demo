"""SQLite 存储：人工复核、审核版本、任务队列、运行设置。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get('DEMO_DB', HERE / 'reviews.sqlite3'))
_lock = threading.RLock()

REVIEW_DB: Path | None = None
SNAPSHOT_DB: Path | None = None
REVIEW_SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    order_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    note TEXT NOT NULL,
    version_no INTEGER,
    material_fingerprint TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS review_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    status TEXT NOT NULL,
    note TEXT NOT NULL,
    version_no INTEGER,
    material_fingerprint TEXT,
    saved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_review_history_order ON review_history(order_id, id DESC);
"""
SCHEMA = REVIEW_SCHEMA + """
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    input_fingerprint TEXT NOT NULL,
    result_json TEXT,
    raw_text TEXT,
    model TEXT,
    prompt_sha TEXT,
    photo_counts TEXT,
    usage_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    UNIQUE(order_id, version_no)
);
CREATE INDEX IF NOT EXISTS idx_versions_order ON versions(order_id, version_no DESC);
CREATE INDEX IF NOT EXISTS idx_versions_fp ON versions(order_id, input_fingerprint);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    input_fingerprint TEXT NOT NULL,
    reason TEXT NOT NULL,
    state TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    version_no INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state, id);
CREATE INDEX IF NOT EXISTS idx_jobs_order ON jobs(order_id, id DESC);
CREATE TABLE IF NOT EXISTS archived_jobs (
    id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL,
    input_fingerprint TEXT NOT NULL,
    reason TEXT NOT NULL,
    state TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    version_no INTEGER,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_archived_jobs_order ON archived_jobs(order_id, id DESC);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deleted_orders (
    order_id TEXT PRIMARY KEY,
    deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def local_time(value: str | None) -> str | None:
    """数据库按 UTC 写入，输出时统一转成本机时区。"""
    if not value:
        return value
    try:
        moment = datetime.strptime(value, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
        return moment.astimezone().strftime('%Y-%m-%d %H:%M:%S')
    except ValueError:
        return value


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA busy_timeout=20000')
    return conn


def init() -> None:
    DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as conn, conn:
        conn.executescript(SCHEMA)
        for table in ('reviews', 'review_history'):
            existing = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
            if 'version_no' not in existing:
                conn.execute(f'ALTER TABLE {table} ADD COLUMN version_no INTEGER')
            if 'material_fingerprint' not in existing:
                conn.execute(f'ALTER TABLE {table} ADD COLUMN material_fingerprint TEXT')
        conn.execute(
            'INSERT INTO review_history (order_id,status,note,version_no,material_fingerprint,saved_at) '
            'SELECT r.order_id,r.status,r.note,r.version_no,r.material_fingerprint,r.updated_at FROM reviews r '
            'WHERE NOT EXISTS (SELECT 1 FROM review_history h WHERE h.order_id=r.order_id '
            'AND h.status=r.status AND h.note=r.note AND h.saved_at=r.updated_at)'
        )


def deleted_order_ids() -> set[str]:
    with closing(connect()) as conn:
        return {row['order_id'] for row in conn.execute('SELECT order_id FROM deleted_orders')}


def deleted_orders_all() -> dict[str, str]:
    with closing(connect()) as conn:
        return {row['order_id']: local_time(row['deleted_at'])
                for row in conn.execute('SELECT order_id,deleted_at FROM deleted_orders')}


def soft_delete_order(order_id: str) -> dict | None:
    """Hide an order without removing its reviews, versions or task history."""
    if not isinstance(order_id, str) or not order_id:
        return None
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM deleted_orders WHERE order_id=?', (order_id,)).fetchone():
            return None
        conn.execute('INSERT INTO deleted_orders(order_id) VALUES (?)', (order_id,))
        cancelled = conn.execute(
            "UPDATE jobs SET state='cancelled',message='订单移入回收站，任务未开始已取消',"
            "finished_at=CURRENT_TIMESTAMP WHERE order_id=? AND state='queued' "
            'AND started_at IS NULL AND version_no IS NULL', (order_id,)
        ).rowcount
        row = conn.execute('SELECT deleted_at FROM deleted_orders WHERE order_id=?', (order_id,)).fetchone()
        return {'order_id': order_id, 'deleted_at': local_time(row['deleted_at']), 'cancelled_jobs': cancelled}


def restore_deleted_order(order_id: str) -> bool:
    if not isinstance(order_id, str) or not order_id:
        return False
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        cur = conn.execute('DELETE FROM deleted_orders WHERE order_id=?', (order_id,))
        return cur.rowcount == 1


# ---------- 人工复核 ----------

def version_connect(*, review=False) -> sqlite3.Connection:
    """Read the disposable history and persistent local results without copying either."""
    conn = review_connect() if review else connect()
    if SNAPSHOT_DB is not None:
        conn.execute('ATTACH DATABASE ? AS history', (str(SNAPSHOT_DB),))
        local = 'snapshot' if review else 'main'
        conn.execute(f"""CREATE TEMP VIEW versions AS
            SELECT * FROM history.versions UNION ALL
            SELECT * FROM {local}.versions WHERE order_id NOT IN (SELECT order_id FROM history.protected)""")
    return conn


def review_connect() -> sqlite3.Connection:
    if REVIEW_DB is None:
        return connect()
    # Attach the local version store for the optimistic check in the same transaction.
    conn = sqlite3.connect(REVIEW_DB, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute('ATTACH DATABASE ? AS snapshot', (str(DB),))
    return conn


def reviews_all() -> dict[str, dict]:
    with closing(review_connect()) as conn:
        return {r['order_id']: {'status': r['status'], 'note': r['note'],
                                'version_no': r['version_no'],
                                'material_fingerprint': r['material_fingerprint'],
                                'updated_at': local_time(r['updated_at'])}
                for r in conn.execute('SELECT order_id,status,note,version_no,material_fingerprint,updated_at FROM reviews')}


def review_get(order_id: str) -> dict | None:
    with closing(review_connect()) as conn:
        row = conn.execute('SELECT status,note,version_no,material_fingerprint,updated_at FROM reviews WHERE order_id=?', (order_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item['updated_at'] = local_time(item['updated_at'])
        return item


def review_history_list(order_id: str, limit: int = 100) -> list[dict]:
    with closing(review_connect()) as conn:
        rows = conn.execute(
            'SELECT id,status,note,version_no,material_fingerprint,saved_at FROM review_history '
            'WHERE order_id=? ORDER BY id DESC LIMIT ?',
            (order_id, max(1, min(limit, 500))),
        ).fetchall()
    return [{**dict(row), 'saved_at': local_time(row['saved_at'])} for row in rows]


def review_for(order_id: str, version_no: int | None, material_fingerprint: str) -> dict | None:
    item = review_get(order_id)
    if (item and item['version_no'] == version_no and
            item['material_fingerprint'] == material_fingerprint):
        return item
    return None


def review_upsert(order_id: str, status: str, note: str, *, version_no: int | None,
                  material_fingerprint: str, expected_latest_version_no: int | None) -> dict | None:
    if not isinstance(material_fingerprint, str) or not material_fingerprint:
        raise ValueError('人工复核缺少材料指纹')
    with _lock, closing(version_connect(review=True)) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        versions = 'snapshot.versions' if REVIEW_DB is not None and SNAPSHOT_DB is None else 'versions'
        current = conn.execute(f'SELECT MAX(version_no) FROM {versions} WHERE order_id=?', (order_id,)).fetchone()[0]
        if current != expected_latest_version_no:
            return None
        cur = conn.execute(
            'INSERT INTO review_history (order_id,status,note,version_no,material_fingerprint) VALUES (?,?,?,?,?)',
            (order_id, status, note, version_no, material_fingerprint),
        )
        saved = conn.execute('SELECT saved_at FROM review_history WHERE id=?', (cur.lastrowid,)).fetchone()[0]
        conn.execute(
            'INSERT INTO reviews (order_id,status,note,version_no,material_fingerprint,updated_at) VALUES (?,?,?,?,?,?) '
            'ON CONFLICT(order_id) DO UPDATE SET status=excluded.status,note=excluded.note,'
            'version_no=excluded.version_no,material_fingerprint=excluded.material_fingerprint,updated_at=excluded.updated_at',
            (order_id, status, note, version_no, material_fingerprint, saved),
        )
        return {'status': status, 'note': note, 'version_no': version_no,
                'material_fingerprint': material_fingerprint, 'updated_at': local_time(saved)}


# ---------- 审核版本 ----------

def _version_row(row: sqlite3.Row) -> dict:
    data = dict(row)
    for key in ('created_at', 'finished_at'):
        if key in data:
            data[key] = local_time(data[key])
    if data.get('result_json'):
        data['result'] = json.loads(data.pop('result_json'))
    else:
        data.pop('result_json', None)
        data['result'] = None
    if data.get('photo_counts'):
        data['photo_counts'] = json.loads(data['photo_counts'])
    if data.get('usage_json'):
        data['usage'] = json.loads(data.pop('usage_json'))
    else:
        data.pop('usage_json', None)
    return data


def version_add(order_id: str, *, source: str, status: str, fingerprint: str, result: dict | None = None,
                raw: str = '', model: str = '', prompt_sha: str = '', photo_counts: dict | None = None,
                usage: dict | None = None, error: str = '') -> int:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT COALESCE(MAX(version_no),0) FROM versions WHERE order_id=?', (order_id,)).fetchone()
        version_no = int(row[0]) + 1
        conn.execute(
            'INSERT INTO versions (order_id,version_no,source,status,input_fingerprint,result_json,raw_text,model,'
            'prompt_sha,photo_counts,usage_json,error,finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)',
            (order_id, version_no, source, status, fingerprint,
             json.dumps(result, ensure_ascii=False) if result is not None else None,
             raw, model, prompt_sha,
             json.dumps(photo_counts, ensure_ascii=False) if photo_counts else None,
             json.dumps(usage, ensure_ascii=False) if usage else None,
             error),
        )
        return version_no


def job_succeed_with_version(job_id: int, *, order_id: str, source: str, fingerprint: str,
                             result: dict, raw: str, model: str = '', prompt_sha: str = '',
                             photo_counts: dict | None = None, usage: dict | None = None) -> int:
    """在同一 SQLite 事务中保存成功版本并完成任务。"""
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        job = conn.execute('SELECT order_id,state FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not job or job['order_id'] != order_id or job['state'] != 'running':
            raise RuntimeError('审核任务状态已变化，未写入结果')
        version_no = int(conn.execute(
            'SELECT COALESCE(MAX(version_no),0)+1 FROM versions WHERE order_id=?', (order_id,)
        ).fetchone()[0])
        conn.execute(
            'INSERT INTO versions (order_id,version_no,source,status,input_fingerprint,result_json,raw_text,model,'
            'prompt_sha,photo_counts,usage_json,error,finished_at) VALUES (?,?,?,\'success\',?,?,?,?,?,?,?,\'\',CURRENT_TIMESTAMP)',
            (order_id, version_no, source, fingerprint, json.dumps(result, ensure_ascii=False), raw,
             model, prompt_sha, json.dumps(photo_counts, ensure_ascii=False) if photo_counts else None,
             json.dumps(usage, ensure_ascii=False) if usage else None),
        )
        changed = conn.execute(
            "UPDATE jobs SET state='succeeded',message='',version_no=?,finished_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND state='running'", (version_no, job_id)
        ).rowcount
        if changed != 1:
            raise RuntimeError('审核任务未能完成，已回滚成功版本')
        attempt = conn.execute('SELECT value FROM settings WHERE key=?',
                               (DIRECT_ATTEMPT+str(job_id),)).fetchone()
        if attempt:
            record = json.loads(attempt[0])
            record['stage'] = 'completed'
            record['version_no'] = version_no
            conn.execute('UPDATE settings SET value=? WHERE key=?',
                         (json.dumps(record, ensure_ascii=False), DIRECT_ATTEMPT+str(job_id)))
        return version_no


def job_fail_with_version(job_id: int, *, order_id: str, source: str, fingerprint: str,
                          error: str, raw: str, model: str = '', prompt_sha: str = '',
                          photo_counts: dict | None = None) -> int:
    """将已收到但无效的回执与任务失败状态原子写入。"""
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        job = conn.execute('SELECT order_id,state FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not job or job['order_id'] != order_id or job['state'] != 'running':
            raise RuntimeError('审核任务状态已变化，未写入失败版本')
        version_no = int(conn.execute(
            'SELECT COALESCE(MAX(version_no),0)+1 FROM versions WHERE order_id=?', (order_id,)
        ).fetchone()[0])
        conn.execute(
            'INSERT INTO versions (order_id,version_no,source,status,input_fingerprint,raw_text,model,prompt_sha,'
            'photo_counts,error,finished_at) VALUES (?,?,?,\'failed\',?,?,?,?,?,?,CURRENT_TIMESTAMP)',
            (order_id, version_no, source, fingerprint, raw, model, prompt_sha,
             json.dumps(photo_counts, ensure_ascii=False) if photo_counts else None, error[:2000]),
        )
        changed = conn.execute(
            "UPDATE jobs SET state='failed',message=?,version_no=?,finished_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND state='running'", (error[:1000], version_no, job_id)
        ).rowcount
        if changed != 1:
            raise RuntimeError('审核任务未能失败，已回滚失败版本')
        attempt = conn.execute('SELECT value FROM settings WHERE key=?',
                               (DIRECT_ATTEMPT+str(job_id),)).fetchone()
        if attempt:
            record = json.loads(attempt[0])
            record['stage'] = 'rejected'
            record['version_no'] = version_no
            conn.execute('UPDATE settings SET value=? WHERE key=?',
                         (json.dumps(record, ensure_ascii=False), DIRECT_ATTEMPT+str(job_id)))
        return version_no


def version_latest(order_id: str) -> dict | None:
    with closing(version_connect()) as conn:
        row = conn.execute('SELECT * FROM versions WHERE order_id=? ORDER BY version_no DESC LIMIT 1', (order_id,)).fetchone()
        return _version_row(row) if row else None


def version_has_job(order_id: str, version_no: int, fingerprint: str, state: str) -> bool:
    if state not in ('succeeded','failed'):
        return False
    with closing(connect()) as conn:
        return bool(conn.execute(
            "SELECT 1 FROM jobs WHERE order_id=? AND version_no=? AND input_fingerprint=? AND state=? "
            "UNION ALL SELECT 1 FROM archived_jobs WHERE order_id=? AND version_no=? AND input_fingerprint=? "
            "AND state=? LIMIT 1",
            (order_id,version_no,fingerprint,state,order_id,version_no,fingerprint,state)).fetchone())


def version_get(order_id: str, version_no: int) -> dict | None:
    with closing(version_connect()) as conn:
        row = conn.execute('SELECT * FROM versions WHERE order_id=? AND version_no=?', (order_id, version_no)).fetchone()
        return _version_row(row) if row else None


def versions_list(order_id: str) -> list[dict]:
    with closing(version_connect()) as conn:
        rows = conn.execute(
            'SELECT version_no,source,status,created_at,finished_at,error,result_json FROM versions '
            'WHERE order_id=? ORDER BY version_no DESC', (order_id,)
        ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        for key in ('created_at', 'finished_at'):
            item[key] = local_time(item[key])
        result = json.loads(item.pop('result_json')) if item['result_json'] else None
        item.pop('result_json', None)
        item['ai_status'] = (result or {}).get('visual_screening_status', '')
        out.append(item)
    return out


def initial_fingerprints() -> list[tuple[str, str]]:
    with closing(connect()) as conn:
        rows = conn.execute("SELECT order_id,input_fingerprint FROM versions WHERE version_no=1 AND source='initial'").fetchall()
    return [(r[0], r[1]) for r in rows]


def set_version_fingerprint(order_id: str, version_no: int, fingerprint: str) -> None:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('UPDATE versions SET input_fingerprint=? WHERE order_id=? AND version_no=?',
                     (fingerprint, order_id, version_no))


def has_version(order_id: str, fingerprint: str) -> bool:
    with closing(connect()) as conn:
        row = conn.execute('SELECT 1 FROM versions WHERE order_id=? AND input_fingerprint=? LIMIT 1',
                           (order_id, fingerprint)).fetchone()
        return row is not None


def version_count() -> int:
    with closing(version_connect()) as conn:
        return int(conn.execute('SELECT COUNT(*) FROM versions').fetchone()[0])


def latest_success_versions() -> dict[str, dict]:
    with closing(version_connect()) as conn:
        rows = conn.execute(
            "SELECT v.* FROM versions v JOIN (SELECT order_id, MAX(version_no) AS m FROM versions "
            "WHERE status='success' GROUP BY order_id) t ON v.order_id=t.order_id AND v.version_no=t.m"
        ).fetchall()
    return {row['order_id']: _version_row(row) for row in rows}


def latest_versions() -> dict[str, dict]:
    with closing(version_connect()) as conn:
        rows = conn.execute(
            'SELECT v.* FROM versions v JOIN (SELECT order_id, MAX(version_no) AS m FROM versions GROUP BY order_id) t '
            'ON v.order_id=t.order_id AND v.version_no=t.m'
        ).fetchall()
    return {row['order_id']: _version_row(row) for row in rows}


# ---------- 任务队列 ----------

ACTIVE = ('queued', 'running', 'waiting_material', 'dispatch_unknown', 'return_pending')


def active_for_screening() -> dict:
    with closing(connect()) as conn:
        rows=conn.execute('SELECT order_id,input_fingerprint,state FROM jobs '
                          'WHERE state IN (?,?,?,?,?) ORDER BY id', ACTIVE)
        result={}
        for oid,fp,state in rows:
            result.setdefault(oid,{})[fp]=state
        return result


def job_active(order_id: str, fingerprint: str) -> dict | None:
    with closing(connect()) as conn:
        row = conn.execute(
            'SELECT * FROM jobs WHERE order_id=? AND input_fingerprint=? AND state IN (?,?,?,?,?) '
            'ORDER BY id DESC LIMIT 1', (order_id, fingerprint, *ACTIVE)
        ).fetchone()
        return dict(row) if row else None


def _review_cursor(conn, oid):
    # A completed or archived job also invalidates a stale selection, even without a result.
    return tuple(conn.execute(
        'SELECT COALESCE((SELECT MAX(version_no) FROM versions WHERE order_id=?),0),'
        'MAX(COALESCE((SELECT MAX(id) FROM jobs WHERE order_id=?),0),'
        'COALESCE((SELECT MAX(id) FROM archived_jobs WHERE order_id=?),0))',
        (oid,oid,oid)).fetchone())


def review_cursors(order_ids):
    with closing(connect()) as conn:
        return {oid:_review_cursor(conn,oid) for oid in order_ids}


def job_enqueue(order_id: str, fingerprint: str, reason: str, *, state: str = 'queued', message: str = '', version_no: int | None = None,
                expected_cursor: tuple | None = None, review_batch_id=None, material_id=None) -> int | None:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM deleted_orders WHERE order_id=?', (order_id,)).fetchone():
            return None
        if conn.execute(
                "SELECT 1 FROM jobs WHERE order_id=? AND state IN ('dispatch_unknown','return_pending') LIMIT 1",
                (order_id,)).fetchone():
            return None
        if reason=='auto' and material_id and conn.execute(
                'SELECT 1 FROM settings WHERE key=?',(PAUSED_MATERIAL+material_id,)).fetchone():
            return None
        if review_batch_id:
            if reason!='manual' or not material_id or state!='queued' or conn.execute(
                    'SELECT 1 FROM settings WHERE key=?',(STOP_REQUEST+review_batch_id,)).fetchone():
                return None
        if expected_cursor is not None:
            if (_review_cursor(conn,order_id) != expected_cursor or conn.execute(
                    "SELECT 1 FROM jobs WHERE order_id=? AND state IN ('queued','running','dispatch_unknown','return_pending')",
                    (order_id,)).fetchone()):
                return None
        row = conn.execute(
            'SELECT id FROM jobs WHERE order_id=? AND input_fingerprint=? AND state IN (?,?,?,?,?) LIMIT 1',
            (order_id, fingerprint, *ACTIVE)
        ).fetchone()
        if row:
            return None
        cur = conn.execute(
            'INSERT INTO jobs (order_id,input_fingerprint,reason,state,message,version_no,finished_at) '
            "VALUES (?,?,?,?,?,?,CASE WHEN ?='waiting_material' THEN CURRENT_TIMESTAMP ELSE NULL END)",
            (order_id, fingerprint, reason, state, message, version_no, state),
        )
        if review_batch_id:
            # Membership is committed with this job, never inferred from time, folder or ID ranges.
            jid=str(cur.lastrowid)
            conn.executemany('INSERT INTO settings(key,value) VALUES (?,?)',
                             [(SELECTED+ jid,review_batch_id),(MATERIAL+ jid,material_id)])
        return int(cur.lastrowid)


SELECTED='user-review-batch:v1:'
MATERIAL='user-review-material:v1:'
STOP_REQUEST='user-review-stop:v1:'
PAUSED_MATERIAL='user-review-paused:v1:'
DIRECT_ATTEMPT='direct-attempt:v1:'
QUEUE_PAUSED='audit-queue-paused:v1'


def _batch_rows(conn, key=None):
    sql=(
        "SELECT j.id,j.state,j.created_at,b.value AS batch_id,m.value AS material_id,"
        "(j.live=1 AND j.state='queued' AND j.started_at IS NULL AND j.finished_at IS NULL "
        " AND j.version_no IS NULL AND m.value IS NOT NULL AND r.key IS NULL) AS stoppable "
        "FROM (SELECT id,state,created_at,started_at,finished_at,version_no,1 AS live FROM jobs WHERE reason='manual' "
        "UNION ALL SELECT id,state,created_at,started_at,finished_at,version_no,0 FROM archived_jobs WHERE reason='manual') j "
        "JOIN settings b ON b.key=? || j.id LEFT JOIN settings m ON m.key=? || j.id "
        "LEFT JOIN settings r ON r.key='bridge-recovery:v1:' || j.id ")
    args=(SELECTED,MATERIAL)
    if key is not None:
        sql+='WHERE b.value=? '
        args+=(key,)
    return list(conn.execute(sql+'ORDER BY j.id',args))


def _batch_status(key,rows):
    cancelled=sum(r['state']=='cancelled' for r in rows)
    waiting=sum(r['stoppable'] for r in rows)
    processing=sum(r['state'] in ('queued','running','dispatch_unknown','return_pending') for r in rows)-waiting
    return dict(review_batch_id=key,started_at=local_time(rows[0]['created_at']),total=len(rows),
                cancellable=waiting,processing=processing,cancelled=cancelled,
                finished=len(rows)-waiting-processing-cancelled)


def active_review_batches():
    with closing(connect()) as conn:
        groups={}
        for r in _batch_rows(conn):
            groups.setdefault(r['batch_id'],[]).append(r)
        batches=[_batch_status(k,rows) for k,rows in groups.items()]
        return [g for g in reversed(batches) if g['cancellable'] or g['processing']]


def stop_review_batch(key):
    if not isinstance(key,str) or len(key)!=32 or any(c not in '0123456789abcdef' for c in key):
        return None
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        rows=_batch_rows(conn,key)
        if not rows:return None
        conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES (?,CURRENT_TIMESTAMP)",(STOP_REQUEST+key,))
        stopped=0
        for row in rows:
            if not row['stoppable']:continue
            changed=conn.execute("UPDATE jobs SET state='cancelled',finished_at=CURRENT_TIMESTAMP,"
                "message='已按本次批量重审要求停止排队，未启动审核' WHERE id=? AND state='queued' AND started_at IS NULL",
                (row['id'],)).rowcount
            if changed:
                conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES (?,CURRENT_TIMESTAMP)",
                             (PAUSED_MATERIAL+row['material_id'],))
                stopped+=1
        return dict(_batch_status(key,_batch_rows(conn,key)),stopped_now=stopped)


def resubmit_parked(job, record, fingerprint):
    """原子登记替代任务。原回执、输入指纹、任务号和桥接凭据原样保留。"""
    jid, oid = job['id'], job['order_id']
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        proof = conn.execute('SELECT value FROM settings WHERE key=?', ('bridge-recovery:v1:'+str(jid),)).fetchone()
        if (not row or row['state'] not in ('return_pending', 'dispatch_unknown') or
                row['state'] != job['state'] or row['order_id'] != oid or row['version_no'] is not None or
                row['input_fingerprint'] != record['fp'] or record['stage'] != 'operator' or
                not proof or json.loads(proof[0]) != record or _review_cursor(conn, oid) != (record['base'], jid)):
            return None
        if conn.execute("SELECT 1 FROM jobs WHERE order_id=? AND id<>? AND state IN "
                        "('queued','running','return_pending','dispatch_unknown')", (oid,jid)).fetchone():
            return None
        membership = conn.execute('SELECT value FROM settings WHERE key=?', (SELECTED+str(jid),)).fetchone()
        material = conn.execute('SELECT value FROM settings WHERE key=?', (MATERIAL+str(jid),)).fetchone()
        batch_id = membership[0] if membership else None
        material_id = material[0] if material else None
        if batch_id and conn.execute('SELECT 1 FROM settings WHERE key=?', (STOP_REQUEST+batch_id,)).fetchone():
            return None
        cur = conn.execute("INSERT INTO jobs(order_id,input_fingerprint,reason,state) VALUES (?,?,'manual','queued')",
                           (oid, fingerprint))
        conn.execute("INSERT INTO settings(key,value) VALUES (?,?)",
                     ('manual-resubmit:v1:'+str(jid),json.dumps(dict(previous_state=row['state'],new_job=cur.lastrowid,
                                                                    review_batch_id=batch_id))))
        if batch_id:
            conn.executemany('INSERT INTO settings(key,value) VALUES (?,?)',
                             [(SELECTED+str(cur.lastrowid),batch_id),(MATERIAL+str(cur.lastrowid),material_id)])
        conn.execute('INSERT INTO settings(key,value) VALUES (?,?)',
                     ('job-replacement:v1:'+str(cur.lastrowid),str(jid)))
        conn.execute("UPDATE jobs SET state='resubmitted' WHERE id=?", (jid,))
        return cur.lastrowid


def job_claim() -> dict | None:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        paused = conn.execute('SELECT value FROM settings WHERE key=?', (QUEUE_PAUSED,)).fetchone()
        if paused and paused[0] == '1':
            return None
        row = conn.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None
        conn.execute("UPDATE jobs SET state='running', started_at=CURRENT_TIMESTAMP WHERE id=?", (row['id'],))
        job = dict(row)
        job['state'] = 'running'
        return job


def queue_pause_set(paused: bool, *, sync_auto=False) -> dict:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('INSERT INTO settings(key,value) VALUES (?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (QUEUE_PAUSED, '1' if paused else '0'))
        if sync_auto:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES ('auto_enabled',?)",
                         ('0' if paused else '1',))
        counts = dict(conn.execute("SELECT state, COUNT(*) FROM jobs WHERE state IN ('queued','running') GROUP BY state"))
        return {'paused': paused, 'queued': counts.get('queued', 0), 'running': counts.get('running', 0)}


def job_finish(job_id: int, state: str, *, message: str = '', version_no: int | None = None) -> None:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('UPDATE jobs SET state=?, message=?, version_no=?, finished_at=CURRENT_TIMESTAMP WHERE id=?',
                     (state, message[:1000], version_no, job_id))


def direct_attempt(job_id: int) -> dict:
    value = setting_get(DIRECT_ATTEMPT + str(job_id), '{}')
    try:
        record = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def direct_attempt_update(job_id: int, **values) -> dict:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT value FROM settings WHERE key=?',
                           (DIRECT_ATTEMPT + str(job_id),)).fetchone()
        try:
            record = json.loads(row[0]) if row else {}
        except (TypeError, ValueError):
            raise RuntimeError('直连恢复记录损坏')
        record.update(values)
        conn.execute('INSERT INTO settings(key,value) VALUES (?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (DIRECT_ATTEMPT + str(job_id), json.dumps(record, ensure_ascii=False)))
        return record


def direct_prepare(job_id: int, receipt_path: str) -> dict:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT order_id,state FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row or row['state'] != 'running':
            raise RuntimeError('直连任务状态已变化')
        item = conn.execute('SELECT value FROM settings WHERE key=?',
                            (DIRECT_ATTEMPT + str(job_id),)).fetchone()
        record = json.loads(item[0]) if item else {}
        history = list(record.get('history') or [])
        if record.get('attempt_no'):
            history.append({k:record.get(k) for k in ('attempt_no','stage','receipt_path','error','proof')})
        record = {
            'attempt_no': int(record.get('attempt_no',0))+1,
            'stage': 'prepared',
            'receipt_path': receipt_path,
            'base_version': conn.execute(
                'SELECT COALESCE(MAX(version_no),0) FROM versions WHERE order_id=?', (row['order_id'],)
            ).fetchone()[0],
            'history': history,
        }
        conn.execute('INSERT INTO settings(key,value) VALUES (?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (DIRECT_ATTEMPT + str(job_id), json.dumps(record, ensure_ascii=False)))
        return record


def direct_retry(job_id: int, verification_note: str = '') -> bool:
    note = verification_note.strip()
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        job = conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not job or job['state'] not in ('failed','dispatch_unknown') or job['version_no'] is not None:
            return False
        item = conn.execute('SELECT value FROM settings WHERE key=?',
                            (DIRECT_ATTEMPT + str(job_id),)).fetchone()
        if not item:
            return False
        record = json.loads(item[0])
        stage = record.get('stage')
        receipt = Path(record.get('receipt_path',''))
        safe_local = job['state']=='failed' and stage=='not_sent'
        verified_remote = (job['state']=='dispatch_unknown' and stage=='sending' and
                           len(note)>=12 and not (receipt.is_file() and not receipt.is_symlink()))
        if not (safe_local or verified_remote):
            return False
        latest = conn.execute('SELECT COALESCE(MAX(version_no),0) FROM versions WHERE order_id=?',
                              (job['order_id'],)).fetchone()[0]
        if latest != record.get('base_version'):
            return False
        if conn.execute("SELECT 1 FROM jobs WHERE order_id=? AND id<>? AND state IN "
                        "('queued','running','return_pending','dispatch_unknown')",
                        (job['order_id'],job_id)).fetchone():
            return False
        record['proof'] = note if verified_remote else '原始请求未进入网络发送阶段'
        record['stage'] = 'retry_authorized'
        conn.execute('UPDATE settings SET value=? WHERE key=?',
                     (json.dumps(record, ensure_ascii=False), DIRECT_ATTEMPT + str(job_id)))
        message = '人工核实后重试：' + note if verified_remote else '确认请求未发送，安全重试'
        conn.execute("UPDATE jobs SET state='queued',message=?,started_at=NULL,finished_at=NULL WHERE id=?",
                     (message[:1000],job_id))
        return True


def direct_requeue_receipt(job_id: int, verification_note: str) -> bool:
    note=verification_note.strip()
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        job=conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
        item=conn.execute('SELECT value FROM settings WHERE key=?',
                          (DIRECT_ATTEMPT+str(job_id),)).fetchone()
        if not job or job['state']!='dispatch_unknown' or job['version_no'] is not None or not item or len(note)<12:
            return False
        record=json.loads(item[0])
        receipt=Path(record.get('receipt_path',''))
        if record.get('stage')!='response_received' or not record.get('manual_received') or not receipt.is_file() or receipt.is_symlink():
            return False
        if conn.execute('SELECT COALESCE(MAX(version_no),0) FROM versions WHERE order_id=?',
                        (job['order_id'],)).fetchone()[0]!=record.get('base_version'):
            return False
        if conn.execute("SELECT 1 FROM jobs WHERE order_id=? AND id<>? AND state IN "
                        "('queued','running','return_pending','dispatch_unknown')",
                        (job['order_id'],job_id)).fetchone():
            return False
        record['proof']=note
        record['stage']='response_received'
        conn.execute('UPDATE settings SET value=? WHERE key=?',
                     (json.dumps(record,ensure_ascii=False),DIRECT_ATTEMPT+str(job_id)))
        conn.execute("UPDATE jobs SET state='queued',message='已核实并补交原始回执，恢复本地校验',"
                     "started_at=NULL,finished_at=NULL WHERE id=?",(job_id,))
        return True


def direct_close_unknown(job_id: int, verification_note: str) -> bool:
    note=verification_note.strip()
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        job=conn.execute('SELECT state,version_no FROM jobs WHERE id=?',(job_id,)).fetchone()
        item=conn.execute('SELECT value FROM settings WHERE key=?',
                          (DIRECT_ATTEMPT+str(job_id),)).fetchone()
        if not job or job['state']!='dispatch_unknown' or job['version_no'] is not None or not item or len(note)<12:
            return False
        record=json.loads(item[0])
        if record.get('stage') not in ('sending','response_received'):
            return False
        receipt=Path(record.get('receipt_path',''))
        if receipt.is_file() and not receipt.is_symlink():
            return False
        record['stage']='closed_unresolved'
        record['close_reason']=note
        conn.execute('UPDATE settings SET value=? WHERE key=?',
                     (json.dumps(record,ensure_ascii=False),DIRECT_ATTEMPT+str(job_id)))
        conn.execute("UPDATE jobs SET state='failed',message=?,finished_at=CURRENT_TIMESTAMP WHERE id=?",
                     (('人工核实后关闭，未生成审核结论：'+note)[:1000],job_id))
        return True


def _job_row(row: sqlite3.Row) -> dict:
    item = dict(row)
    for key in ('created_at', 'started_at', 'finished_at'):
        item[key] = local_time(item[key])
    return item


def job_get(job_id: int) -> dict | None:
    with closing(connect()) as conn:
        row = conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        return _job_row(row) if row else None


def job_cancel_queued(job_id: int) -> dict | None:
    """Cancel only a queued job that the worker has not claimed yet; retain its row."""
    try:
        job_id = int(job_id)
    except (TypeError, ValueError):
        return None
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if (not row or row['state'] != 'queued' or row['started_at'] is not None
                or row['version_no'] is not None):
            return None
        conn.execute(
            "UPDATE jobs SET state='cancelled',message='人工取消：任务尚未开始',finished_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND state='queued' AND started_at IS NULL AND version_no IS NULL",
            (job_id,),
        )
        saved = conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        return _job_row(saved)


def jobs_list(limit: int = 50, order_id: str | None = None, *, active_only=False, completed=None) -> list[dict]:
    with closing(connect()) as conn:
        if active_only:
            rows = conn.execute("SELECT * FROM jobs WHERE state IN ('queued','running','dispatch_unknown','return_pending') ORDER BY id").fetchall()
        elif completed is not None:
            rows = conn.execute("SELECT * FROM jobs WHERE state IN ('succeeded','failed','waiting_material','cancelled','resubmitted') "
                                "AND (?='' OR state=?) ORDER BY id DESC LIMIT ?",(completed,completed,limit)).fetchall()
        elif order_id:
            rows = conn.execute('SELECT * FROM jobs WHERE order_id=? ORDER BY id DESC LIMIT ?', (order_id, limit)).fetchall()
        else:
            rows = conn.execute('SELECT * FROM jobs ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
        items = [_job_row(r) for r in rows]
        for item in items:
            proof = conn.execute('SELECT value FROM settings WHERE key=?', ('bridge-recovery:v1:'+str(item['id']),)).fetchone()
            try:
                item['can_resubmit'] = bool(item['state'] in ('dispatch_unknown','return_pending') and
                                             proof and json.loads(proof[0]).get('stage')=='operator')
            except (ValueError, AttributeError):
                item['can_resubmit'] = False
            direct = conn.execute('SELECT value FROM settings WHERE key=?',
                                  (DIRECT_ATTEMPT+str(item['id']),)).fetchone()
            try:
                record = json.loads(direct[0]) if direct else {}
                item['direct_retry'] = (item['state']=='failed' and record.get('stage')=='not_sent')
                item['direct_verify_retry'] = (item['state']=='dispatch_unknown' and record.get('stage')=='sending')
                receipt = Path(record.get('receipt_path',''))
                missing_receipt = not (receipt.is_file() and not receipt.is_symlink())
                item['direct_restore_receipt'] = (item['state']=='dispatch_unknown' and
                                                   record.get('stage') in ('sending','response_received') and missing_receipt)
                item['direct_close'] = item['direct_restore_receipt']
            except (TypeError, ValueError):
                item['direct_retry'] = item['direct_verify_retry'] = False
                item['direct_restore_receipt'] = item['direct_close'] = False
        return items


def jobs_archive_completed() -> int:
    """将已结束任务转存到独立归档表，活动任务继续留在队列中。"""
    completed = ('succeeded', 'failed', 'waiting_material','cancelled','resubmitted')
    with _lock, closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        rows = conn.execute(
            'SELECT * FROM jobs WHERE state IN (?,?,?,?,?) ORDER BY id', completed
        ).fetchall()
        for row in rows:
            conn.execute(
                'INSERT OR IGNORE INTO archived_jobs '
                '(id,order_id,input_fingerprint,reason,state,message,version_no,created_at,started_at,finished_at) '
                'VALUES (?,?,?,?,?,?,?,?,?,?)',
                tuple(row[key] for key in ('id','order_id','input_fingerprint','reason','state','message',
                                           'version_no','created_at','started_at','finished_at')),
            )
        if rows:
            conn.executemany('DELETE FROM jobs WHERE id=?', [(row['id'],) for row in rows])
        return len(rows)


def archived_jobs_list(limit: int = 100) -> list[dict]:
    with closing(connect()) as conn:
        rows = conn.execute('SELECT * FROM archived_jobs ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
        return [_job_row(r) for r in rows]


def archived_job_count() -> int:
    with closing(connect()) as conn:
        return int(conn.execute('SELECT COUNT(*) FROM archived_jobs').fetchone()[0])


def job_counts() -> dict[str, int]:
    with closing(connect()) as conn:
        rows = conn.execute('SELECT state, COUNT(*) FROM jobs GROUP BY state').fetchall()
    counts = {r[0]: r[1] for r in rows}
    for state in ('queued', 'running', 'waiting_material', 'succeeded', 'failed'):
        counts.setdefault(state, 0)
    return counts


def last_failed_job() -> dict | None:
    with closing(connect()) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE state='failed' ORDER BY id DESC LIMIT 1").fetchone()
        return _job_row(row) if row else None


# ---------- 设置 ----------

def setting_get(key: str, default: str = '') -> str:
    with closing(connect()) as conn:
        row = conn.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return row[0] if row else default


def setting_set(key: str, value: str) -> None:
    with _lock, closing(connect()) as conn, conn:
        conn.execute('INSERT INTO settings (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (key, value))
