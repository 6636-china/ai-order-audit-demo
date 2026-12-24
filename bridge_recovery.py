"""Serialized, durable recovery for newly bound bridge attempts. Never invokes inference."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path

import audit_core
import batch_flow as batch
import store
from bridge.remote_job import parse_json_response

PREFIX = 'bridge-recovery:v1:'
DELAYS = (5, 30, 120)
HELD = ('dispatch_unknown', 'return_pending')
LOCAL_LOCK = threading.Lock()
OWNER = threading.local()
PROTOCOL = 'serialized-v2'


def require_lane():
    if not getattr(OWNER,'active',False):
        raise Stop('调度锁未持有，不允许执行或补取')


@contextmanager
def lane():
    """Serialize the queue and all bridge recovery, including a second local server instance."""
    if not LOCAL_LOCK.acquire(False):
        yield False
        return
    try:
        if os.name == 'posix':
            import fcntl
            with store.DB.with_suffix('.lane.lock').open('a+b') as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    yield False
                    return
                OWNER.active = True
                try:
                    yield True
                finally:
                    OWNER.active = False
                    fcntl.flock(handle, fcntl.LOCK_UN)
            return
        if os.name != 'nt':
            yield False  # Unsupported host cannot promise the same interprocess lock.
            return
        import ctypes
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.CreateMutexW.restype = ctypes.c_void_p
        handle = k.CreateMutexW(None, False, 'Local\\YL-Demo-GB10-worker-v1')
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        h = ctypes.c_void_p(handle)
        acquired = False
        try:
            acquired = k.WaitForSingleObject(h, 0) in (0, 128)
            OWNER.active = acquired
            yield acquired
        finally:
            OWNER.active = False
            if acquired:
                k.ReleaseMutex(h)
            k.CloseHandle(h)
    finally:
        LOCAL_LOCK.release()


class Stop(Exception):
    """An integrity/identity error that must not be automatically retried."""


class ReceiptRejected(ValueError):
    """已收到对应任务的远端回执，但回执不能作为有效审核结果。"""
    def __init__(self, message, raw_text=''):
        self.raw_text = raw_text
        super().__init__(message)


def check(ok, reason):
    if not ok:
        raise Stop(reason)


def load(conn, jid):
    item = conn.execute('SELECT value FROM settings WHERE key=?', (PREFIX + str(jid),)).fetchone()
    return json.loads(item[0]) if item else {}


def save(conn, jid, rec):
    conn.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                 (PREFIX + str(jid), json.dumps(rec, ensure_ascii=False)))


def current(conn, job):
    row = conn.execute('SELECT * FROM jobs WHERE id=?', (job['id'],)).fetchone()
    check(row and all(row[k] == job[k] for k in ('state', 'order_id', 'input_fingerprint', 'reason')),
          '任务状态已变化')


def route(config):
    bridge = config.get('bridge') or {}
    root = bridge.get('remote_dir', '').rstrip('/')
    check(bridge.get('enabled') and re.fullmatch(r'/[\w.-]+(?:/[\w.-]+)*', root)
          and not {'.','..'}.intersection(root.split('/')), '原桥接未启用或配置无效')
    return batch.digest([str(bridge['device']), root, bridge['workspace'], bridge.get('node_exe'),
                         bridge.get('api_url') or config['api_url'], bridge.get('api_key_file')])


def bind(job, folder, config):
    """Persist exact task provenance before the helper can issue any remote command."""
    require_lane()
    rec = dict(task=folder.name, fp=job['input_fingerprint'], oid=job['order_id'],
               route=route(config), bundle=batch.file_sha(folder/'bundle.zip'),
               tries=0, stage='running', due=time.time()+float(config['bridge'].get('timeout_seconds',900))+30)
    if job.get('reason')=='auto':
        ticket=json.loads(store.setting_get('one-time-archived-scan:v1','{}'))
        if ticket.get('state')=='queued' and ticket.get('jobs',{}).get(job['order_id'])==[job['id'],job['input_fingerprint']]:
            rec['reset']=True
    with closing(store.connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        current(conn, job)
        old = load(conn, job['id'])
        check(not old or old['stage']=='retry', '任务已有桥接记录，不重复提交')
        if old:
            check(old['fp']==rec['fp'] and old['oid']==rec['oid'] and old['route']==rec['route'],
                  '重试前材料或通道发生变化')
            rec['retried'] = old['task']
        rec['base'] = conn.execute('SELECT COALESCE(MAX(version_no),0) FROM versions WHERE order_id=?',
                                   (job['order_id'],)).fetchone()[0]
        save(conn, job['id'],rec)
    return rec


def park(job, state, message, *, hard=False, preflight=False):
    """Keep the original task blocking duplicate work; no fake model version on transport errors."""
    with closing(store.connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        current(conn, job)
        rec = load(conn, job['id'])
        check(rec and rec['fp']==job['input_fingerprint'], '缺少原任务凭据')
        if preflight:
            rec['clean_exit'] = True
        state = state if state in HELD else 'dispatch_unknown'
        exhausted = hard or rec['tries'] >= len(DELAYS)
        rec['stage'] = 'operator' if exhausted else 'retry_later'
        suffix = '已停止自动恢复，请核对原回执，勿重复派单' if exhausted else '队列空闲后自动核验原任务'
        if not exhausted:
            rec['due'] = time.time() + DELAYS[rec['tries']]
        note = f"{message}；{suffix}（{rec['task']}）"
        save(conn, job['id'],rec)
        conn.execute('UPDATE jobs SET state=?,message=?,finished_at=CURRENT_TIMESTAMP WHERE id=?',
                     (state,note,job['id']))


def identity(job, rec, config, runs, order):
    return _bound_input(job, rec, config, runs, order)[0]


def _bound_input(job, rec, config, runs, order):
    tid=rec['task']
    check(re.fullmatch('[a-f0-9]{32}',tid) and rec['route']==route(config),'桥接目标或任务编号已变化')
    check(order and order['order_id']==job['order_id']==rec['oid'] and order['photos_ready'] and
          rec['fp']==job['input_fingerprint'],'订单材料已变化')
    folder=batch.safe(batch.safe(runs)/tid)
    bundle=batch.safe(folder/'bundle.zip')
    check(batch.file_sha(bundle)==rec['bundle'],'原任务包摘要不一致')
    with zipfile.ZipFile(bundle) as z:
        j=json.loads(z.read('job.json'))
        check(j['task_id']==tid and j['order_id']==rec['oid'] and j['model']==config['model']
              and j['category']==order['category'], '订单、模型或类别不一致')
        # 已核对原包摘要。仅挂起的原任务可使用上一版精确提示词，保持原始出处。
        digest=hashlib.sha256(j['prompt'].encode('utf-8')).hexdigest()
        previous=(job['state'] in HELD and rec.get('stage') in ('operator','retry_later','running')
                  and order.get('batch_id') and digest in audit_core.previous_prompt_digests(order['category']))
        check(previous or j['prompt']==audit_core.build_prompt(order['category']), '提示词不一致')
        check(rec['fp']==batch.fingerprint(order,config,prompt_signature=digest[:16]), '订单材料已变化')
        entries={'photos/'+phase+'/'+p.name:p for phase,paths in order['image_paths'].items() for p in paths}
        check(len(z.namelist())==len(entries)+2 and set(z.namelist())==set(entries)|{'job.json','remote_job.py'}
              and all(hashlib.sha256(z.read(n)).hexdigest()==batch.file_sha(p) for n,p in entries.items()),
              '任务包内照片与当前材料不一致')
    if any(os.path.lexists(folder/n) for n in ('bridge.state','result.json','result.received','result.recovered')):
        s=json.loads(batch.safe(folder/'send_state.json').read_text(encoding='utf-8'))
        b=config['bridge']
        check(s['status']=='completed' and s['source_sha256']==rec['bundle']
              and s['written_bytes']==s['total_size']==bundle.stat().st_size
              and s['source']==str(bundle) and str(s['device'])==str(b['device'])
              and s['remote_dest']==b['remote_dir'].rstrip('/')+'/'+tid+'/bundle.zip',
              '上传记录或原任务通道不一致')
    return folder,digest[:16]


def validated(path,tid,counts, *, fenced_sha=None, aligned=True, expected_version=None):
    check(batch.safe(path).is_file() and 0<path.stat().st_size<=2_000_000,'回执为空或长度异常')
    source=path.read_bytes()
    try:
        doc=parse_json_response(source.decode('utf-8'),allow_fence=False)
    except (UnicodeDecodeError,ValueError,TypeError) as exc:
        raise ReceiptRejected('已收到远端回执，但回执 JSON 格式无效', source.decode('utf-8','replace')) from exc
    check(doc.get('task_id')==tid, '回执任务号不匹配')
    if fenced_sha is not None:
        # Explicit operator recovery of one pinned legacy parser error. The receipt
        # remains unchanged, including status/trace; no inference or synthetic usage.
        require_lane()
        check(path.name=='result.recovered' and hashlib.sha256(source).hexdigest()==fenced_sha
              and set(doc)=={'task_id','status','raw','error','trace'} and doc['status']=='failed'
              and doc['error']=='JSONDecodeError: Expecting value: line 1 column 1 (char 0)'
              and isinstance(doc['trace'],str) and '/'+tid+'/work/remote_job.py' in doc['trace']
              and 'result = parse_json_response(raw)' in doc['trace']
              and isinstance(doc['raw'],str) and doc['raw'].startswith('```json'),
              '原回执不是已核验的旧版 JSON 包装错误')
        doc['result']=parse_json_response(doc['raw'])
    else:
        if doc.get('status')!='success':
            raise ReceiptRejected('远端已明确返回失败回执：'+str(doc.get('error') or '模型结果无效'),
                                  doc.get('raw') if isinstance(doc.get('raw'),str) else source.decode('utf-8','replace'))
        if not (isinstance(doc.get('raw'),str) and isinstance(doc.get('result'),dict)
                and isinstance(doc.get('usage',{}),dict)):
            raise ReceiptRejected('已收到远端回执，但字段结构无效',
                                  doc.get('raw') if isinstance(doc.get('raw'),str) else source.decode('utf-8','replace'))
        try:
            parsed=parse_json_response(doc['raw'])
        except (ValueError,TypeError) as exc:
            raise ReceiptRejected('已收到远端回执，但模型原始 JSON 无效',doc['raw']) from exc
        if parsed!=doc['result']:
            raise ReceiptRejected('已收到远端回执，但原始 JSON 与结果字段不一致',doc['raw'])
    errors=audit_core.validate_round4(doc['result'],counts,aligned=aligned,expected_version=expected_version)
    if errors:
        raise ReceiptRejected('已收到远端回执，但 Schema 校验失败：'+errors[0],doc.get('raw',''))
    return doc


def accept(job,rec,config,runs,order, *, fenced_sha=None):
    """An interrupted rename resumes from the local receipt. Never overwrite an existing result."""
    folder,prompt_signature=_bound_input(job,rec,config,runs,order)
    final=folder/'result.json'
    paths=[p for p in [final,folder/'result.received',folder/'result.recovered'] if os.path.lexists(p)]
    check(len(paths)==1, '缺少唯一有效回执')
    counts={k:len(v) for k,v in order['image_paths'].items()}
    if fenced_sha is not None:
        check(job['state'] in HELD and job['reason']=='manual' and rec.get('stage')=='operator'
              and job.get('version_no') is None and paths[0]==folder/'result.recovered',
              '不是停在原任务上的人工请求')
    expected_version=audit_core.expected_output_version(order['category'],prompt_signature)
    check(expected_version is not None,'原提示词无法确定回执版本')
    try:
        doc=validated(paths[0],rec['task'],counts,fenced_sha=fenced_sha,
                      aligned=audit_core.aligned_prompt(order['category'],prompt_signature),
                      expected_version=expected_version)
    except ReceiptRejected as exc:
        return reject(job,rec,config,runs,order,exc)
    if paths[0]!=final and fenced_sha is None:
        paths[0].rename(final)
    with closing(store.connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        current(conn,job)
        check(load(conn,job['id'])==rec,'原任务已被处理')
        if fenced_sha is not None:
            check(not conn.execute("SELECT 1 FROM jobs WHERE state IN ('running','queued') OR (order_id=? AND id>?)",
                                   (job['order_id'],job['id'])).fetchone()
                  and batch.file_sha(batch.safe(paths[0]))==fenced_sha,'原任务变化或队列繁忙')
        version=conn.execute('SELECT COALESCE(MAX(version_no),0) FROM versions WHERE order_id=?',
                             (job['order_id'],)).fetchone()[0]+1
        check(version==rec['base']+1,'已有其他审核版本，保留原回执')
        conn.execute("INSERT INTO versions(order_id,version_no,source,status,input_fingerprint,result_json,raw_text,model,prompt_sha,photo_counts,usage_json,error,finished_at) "
                     "VALUES(?,?,?,'success',?,?,?,?,?,?,?,'',CURRENT_TIMESTAMP)",
                     (job['order_id'],version,job['reason'],rec['fp'],json.dumps(doc['result'],ensure_ascii=False),
                      doc['raw'],config['model'],prompt_signature,json.dumps(counts,ensure_ascii=False),json.dumps(doc.get('usage') or {})))
        conn.execute("UPDATE jobs SET state='succeeded',version_no=?,message='',finished_at=CURRENT_TIMESTAMP WHERE id=?",
                     (version,job['id']))
        conn.execute('DELETE FROM settings WHERE key=?',(PREFIX+str(job['id']),))
    return version


def reject(job,rec,config,runs,order,error):
    """Record a received invalid remote receipt as failed, preserving it verbatim."""
    folder,prompt_signature=_bound_input(job,rec,config,runs,order)
    receipt=folder/'result.json'
    if not os.path.lexists(receipt):
        receipt=folder/'result.received'
    if not os.path.lexists(receipt):
        receipt=folder/'result.recovered'
    check(os.path.lexists(receipt) and receipt.is_file() and not receipt.is_symlink(),
          '缺少已接收回执原件')
    raw=error.raw_text or receipt.read_bytes().decode('utf-8','replace')
    counts={k:len(v) for k,v in order['image_paths'].items()}
    with closing(store.connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        current(conn,job)
        check(load(conn,job['id'])==rec,'原任务已被处理')
        latest=conn.execute('SELECT COALESCE(MAX(version_no),0) FROM versions WHERE order_id=?',
                            (job['order_id'],)).fetchone()[0]
        check(latest==rec['base'],'已有其他审核版本，保留原回执')
        version=latest+1
        conn.execute(
            "INSERT INTO versions(order_id,version_no,source,status,input_fingerprint,raw_text,model,prompt_sha,"
            "photo_counts,error,finished_at) VALUES(?,?,?,'failed',?,?,?,?,?,?,CURRENT_TIMESTAMP)",
            (job['order_id'],version,job['reason'],rec['fp'],raw,config['model'],
             prompt_signature,json.dumps(counts,ensure_ascii=False),str(error)[:2000]))
        conn.execute("UPDATE jobs SET state='failed',version_no=?,message=?,finished_at=CURRENT_TIMESTAMP WHERE id=?",
                     (version,str(error)[:1000],job['id']))
        rec['stage']='rejected'
        rec['rejection']=str(error)[:1000]
        save(conn,job['id'],rec)
    return version


def retry_zero(job,rec,folder,config):
    check(not rec.get('retried'), '已用尽一次未提交重试')
    check({p.name for p in folder.iterdir()}=={'bundle.zip','send_state.json'},'无法排除已派单')
    s=json.loads(batch.safe(folder/'send_state.json').read_text(encoding='utf-8'))
    error=str(s.get('error','')).strip()
    timeout=error.startswith("等待远端输出超时 (('Opening the terminal', ':~$', '$ ', '# '))") and error.endswith('rendezvous…')
    b=config['bridge']
    check(s.get('total_size')==(folder/'bundle.zip').stat().st_size and str(s.get('device'))==str(b['device']) and
          s.get('remote_dest')==b['remote_dir'].rstrip('/')+'/'+folder.name+'/bundle.zip', '零传输凭据与原任务或通道不符')
    check(s.get('status')=='failed' and s.get('written_bytes')==0 and s.get('next_chunk_index')==0 and
          s.get('source_sha256')==rec['bundle'] and s.get('source')==str(folder/'bundle.zip') and
          (timeout or error.endswith('rdterm: The relay connection closed.')), '尚不能确认零字节未提交')
    with closing(store.connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        current(conn,job)
        check(load(conn,job['id'])==rec,'重试状态已变')
        check(conn.execute('SELECT COALESCE(MAX(version_no),0) FROM versions WHERE order_id=?',
                           (job['order_id'],)).fetchone()[0]==rec['base'],'已有更新的审核结果')
        rec['stage']='retry'
        save(conn,job['id'],rec)
        conn.execute("UPDATE jobs SET state='queued',message='确认未提交，原任务自动重试一次',"
                     "started_at=NULL,finished_at=NULL WHERE id=?", (job['id'],))


def pull(folder,config):
    """One bounded read-only SHA-checked pull. No dispatch or automatic remote cleanup."""
    require_lane()
    bridge=config['bridge']
    stage=folder/'result.recovered'
    part=folder/'result.recovered.rdterm_part'
    if os.path.lexists(part):
        check(batch.safe(part).is_file(),'临时回执路径异常')
    source=bridge['remote_dir'].rstrip('/')+'/'+folder.name+'/work/result.json'
    cmd=[sys.executable,'-B',str(Path(bridge['workspace'])/'rdterm_pull.py'),source,str(stage),
         '--device',str(bridge['device']),'--node-exe',bridge.get('node_exe') or 'node']
    result=subprocess.run(cmd, capture_output=True, timeout=180)
    if result.returncode!=0:
        error=(result.stdout+result.stderr).decode('utf-8','replace')
        if '不匹配' in error or '校验失败' in error:
            raise Stop('远端身份或文件完整性检查失败')
        raise ConnectionError('未找到原回执' if 'not_found' in error else '原回执拉取失败')


def lane_ready():
    """Called inside lane(): an interrupted child may still be active until its dispatch deadline."""
    require_lane()
    with closing(store.connect()) as conn, conn:
        running=conn.execute("SELECT * FROM jobs WHERE state='running' ORDER BY id LIMIT 1").fetchone()
        if not running:
            return True
        job=dict(running)
        rec=load(conn,job['id'])
        direct_row=conn.execute('SELECT value FROM settings WHERE key=?',
                                (store.DIRECT_ATTEMPT+str(job['id']),)).fetchone()
        if direct_row:
            try:
                direct=json.loads(direct_row[0])
            except (TypeError,ValueError):
                direct={}
            stage=direct.get('stage')
            receipt=Path(direct.get('receipt_path',''))
            belongs=(receipt.is_absolute() and receipt.parent.name=='direct'
                     and receipt.name.startswith(str(job['id'])+'-') and receipt.suffix=='.body')
            if belongs and receipt.is_file() and not receipt.is_symlink():
                data=receipt.read_bytes()
                direct.update(stage='response_received',response_sha256=hashlib.sha256(data).hexdigest())
                conn.execute('UPDATE settings SET value=? WHERE key=?',
                             (json.dumps(direct,ensure_ascii=False),store.DIRECT_ATTEMPT+str(job['id'])))
                conn.execute('UPDATE jobs SET state=\'queued\',message=\'模型回执已保存，恢复本地写入\','
                             'started_at=NULL,finished_at=NULL WHERE id=?',(job['id'],))
                return True
            if stage in ('prepared','retry_authorized','not_sent'):
                direct['stage']='not_sent'
                conn.execute('UPDATE settings SET value=? WHERE key=?',
                             (json.dumps(direct,ensure_ascii=False),store.DIRECT_ATTEMPT+str(job['id'])))
                conn.execute("UPDATE jobs SET state='failed',message='进程中断在请求发送前，可安全重新提交',"
                             "finished_at=CURRENT_TIMESTAMP WHERE id=?",(job['id'],))
                return True
            if stage in ('sending','response_received'):
                conn.execute("UPDATE jobs SET state='dispatch_unknown',message='直连任务中断，已禁止自动重发；请核实原请求或回执',"
                             "finished_at=CURRENT_TIMESTAMP WHERE id=?",(job['id'],))
                return True
        if not rec or rec.get('stage')=='retry':
            # An interrupted direct request, crash before bind, or old worker:
            # no remote identity. Never resubmit, and never block other jobs.
            conn.execute('BEGIN IMMEDIATE')
            current(conn,job)
            if rec:
                rec['stage']='operator'
                save(conn,job['id'],rec)
            conn.execute("UPDATE jobs SET state='dispatch_unknown',message='执行中断，缺少可验证回执编号。请核对原请求，勿重复派单',"
                         "finished_at=CURRENT_TIMESTAMP WHERE id=?", (job['id'],))
            return True
        if rec['due']>time.time():
            return False
        conn.execute('BEGIN IMMEDIATE')
        current(conn,job)
        conn.execute("UPDATE jobs SET state='dispatch_unknown',message='上次运行中断，稍后只核对原回执',"
                     "finished_at=CURRENT_TIMESTAMP WHERE id=?",(job['id'],))
        return True


def reserve(now):
    with closing(store.connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute("SELECT 1 FROM jobs WHERE state='queued'").fetchone():
            return None
        if conn.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():
            return None
        items=conn.execute("SELECT j.*,s.value AS stage_data FROM jobs j JOIN settings s ON s.key=?||j.id "
                           "WHERE j.state IN ('running','return_pending','dispatch_unknown') ORDER BY j.id",(PREFIX,))
        for item in items:
            try:
                rec=json.loads(item['stage_data'])
                if not isinstance(rec,dict) or not isinstance(rec.get('tries'),int) or not isinstance(rec.get('due'),(float,int)):
                    raise ValueError()
            except (TypeError,ValueError):
                conn.execute("UPDATE jobs SET message='补取凭据损坏，停止自动恢复，请核对原回执' WHERE id=?", (item['id'],))
                continue
            if rec.get('stage') not in ('running','retry_later') or now<rec['due']:
                continue
            job=dict(item)
            rec['tries']+=1
            rec['due']=now+210  # after an abrupt exit, allow any existing pull to finish
            save(conn,job['id'],rec)
            return job,rec


def recover_one(config,runs,refresh):
    require_lane()
    pair=reserve(time.time())
    if not pair:
        return False
    job,rec=pair
    state=job['state']
    try:
        order=refresh().get(job['order_id'])
        check(not order or not order.get('archived') or job['reason']=='manual' or bool(rec.get('reset')), '订单已归档，仅保留原回执')
        folder,signature=_bound_input(job,rec,config,runs,order)
        phase=folder/'bridge.state'
        local=any(os.path.lexists(folder/name) for name in ('result.json','result.received','result.recovered'))
        if not local:
            if not os.path.lexists(phase):
                check(signature==audit_core.current_prompt_digest(order['category'])[:16],
                      '旧提示词只核原回执，不重复提交')
                check(state=='dispatch_unknown' and rec.get('clean_exit'), '没有可证实的终端退出标志')
                retry_zero(job,rec,folder,config)
                return True
            marker=batch.safe(phase).read_text(encoding='ascii')
            check(marker in HELD, '原任务阶段未知')
            state=marker
            check(rec['tries']<=len(DELAYS), '已达到自动补取上限')
            pull(folder,config)
        accept(job,rec,config,runs,refresh().get(job['order_id']))
    except (ConnectionError, subprocess.TimeoutExpired) as exc:
        park(job,state,str(exc) if isinstance(exc,ConnectionError) else '回执读取超时')
    except sqlite3.OperationalError:
        park(job,state,'数据库暂不可写，已保留原回执')
    except Stop as exc:
        park(job,state,str(exc),hard=True)
    except Exception:
        park(job,state,'回执损坏、不可读或数据校验异常',hard=True)
    return True
