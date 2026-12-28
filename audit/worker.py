"""后台审核任务队列：自动发现、执行、版本落库。"""
from __future__ import annotations

import json
import hashlib
import os
from contextlib import closing
import subprocess
import sys
import threading
import time
import zipfile
from uuid import uuid4
from pathlib import Path

from . import audit_core, catalog, batch_flow, bridge_recovery as recovery, store

HERE = Path(__file__).resolve().parents[1]
RUNS = Path(os.environ.get('DEMO_RUNS', HERE / 'runs'))


# Historical orders remain opt-in. A verified local reset can arm exactly one scan.
RESET_SCAN = 'one-time-archived-scan:v1'


def approved_reset_job(job):
    if job['reason'] != 'auto':
        return False
    ticket = json.loads(store.setting_get(RESET_SCAN, '{}'))
    return (ticket.get('state') == 'queued' and
            ticket['jobs'].get(job['order_id']) == [job['id'], job['input_fingerprint']])


def reset_scan(orders, config, auto):
    raw = store.setting_get(RESET_SCAN, '')
    if not raw:
        return False
    ticket = json.loads(raw)
    if ticket['state'] == 'done':
        return False
    if ticket['state'] == 'armed':
        if not auto:
            return True
        candidates = {k: batch_flow.fingerprint(o, config) for k, o in orders.items()
                      if o.get('archived') and o['photos_ready']}
        if (len(candidates) != len(orders) or len(candidates) != ticket['count'] or
                batch_flow.digest(candidates) != ticket['digest']):
            raise ValueError('重审清单与归档材料不符，未派单')
        for name, stamp in ticket['batches'].items():
            if (not batch_flow.valid_id(name) or
                    batch_flow.manifest(batch_flow.ROOT / 'processed' / name) != stamp):
                raise ValueError('重审批次已变化')
        with closing(store.connect()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute('SELECT value FROM settings WHERE key=?', (RESET_SCAN,)).fetchone()[0] != raw:
                return True
            if conn.execute("SELECT value FROM settings WHERE key='auto_enabled'").fetchone()[0] != '1':
                return True
            if any(conn.execute('SELECT 1 FROM '+table+' LIMIT 1').fetchone()
                   for table in ('versions','jobs','archived_jobs')):
                raise ValueError('已有审核任务，停止整批重审')
            jobs = {}
            for oid, fp in sorted(candidates.items()):
                cur = conn.execute("INSERT INTO jobs(order_id,input_fingerprint,reason,state) "
                                   "VALUES (?,?,'auto','queued')", (oid,fp))
                jobs[oid] = [cur.lastrowid, fp]
            ticket.update(state='queued', jobs=jobs)
            conn.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(ticket),RESET_SCAN))
        return True
    if ticket['state'] != 'queued':
        raise ValueError('重审清单状态异常')
    with closing(store.connect()) as conn:
        tasks = {row['id']: row for row in conn.execute(
            "SELECT id,order_id,input_fingerprint,reason,state,version_no FROM jobs "
            "UNION ALL SELECT id,order_id,input_fingerprint,reason,state,version_no FROM archived_jobs")}
    groups = {}
    for oid, (jid,fp) in ticket['jobs'].items():
        task = tasks.get(jid)
        if not task or task['state'] not in ('succeeded','failed'):
            return True
        if task['order_id'] != oid or task['reason'] != 'auto' or task['input_fingerprint'] != fp:
            raise ValueError('重审任务不匹配')
        if task['state'] == 'succeeded':
            v = task['version_no']
            if not batch_flow.successful(oid,v,fp):
                raise ValueError('重审结果未落库')
            name = orders[oid]['batch_id']
            groups.setdefault(name,[]).append([oid,v,fp,store.version_get(oid,v)['finished_at']])
    with closing(store.connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT value FROM settings WHERE key=?',(RESET_SCAN,)).fetchone()[0] != raw:
            return True
        for name, rows in groups.items():
            stamp = ticket['batches'][name]
            if batch_flow.manifest(batch_flow.ROOT / 'processed' / name) != stamp:
                raise ValueError('重审期间材料变动，不登记')
            record = dict(state='moved',stamp=stamp,rows=rows)
            conn.execute('INSERT INTO settings(key,value) VALUES (?,?)',
                         (batch_flow.PREFIX+name,json.dumps(record)))
        summary = dict(state='done',count=ticket['count'],succeeded=sum(map(len,groups.values())))
        conn.execute('UPDATE settings SET value=? WHERE key=?',(json.dumps(summary),RESET_SCAN))
    batch_flow.write_ledger(batch_flow.journal())
    return True


class BridgeHold(RuntimeError):
    def __init__(self, state: str, task_id: str):
        self.state = state
        label = '回传待取' if state == 'return_pending' else '远端状态待核'
        super().__init__(f'{label}：{task_id}。请核对原任务，不要重新提交。')


class DirectUnknown(RuntimeError):
    """请求可能已送达服务端，禁止自动重发。"""


class DirectNotSent(RuntimeError):
    """本地传输状态可证明请求尚未发送。"""


class ReceiptRejected(ValueError):
    def __init__(self, message, raw_text=''):
        self.raw_text = raw_text
        super().__init__(message)


def material_key(order):
    fields=order.get('input_row') or [
        order.get(k) for k in ('start_time','end_time','address','staff','elder_code','elder_name','elder_age')
    ]
    evidence=[
        [phase, [[path.name, batch_flow.file_sha(path)] for path in sorted(order['image_paths'][phase], key=lambda p:p.name)]]
        for phase in ('开始','结束')
    ]
    return batch_flow.digest([
        order['order_id'], order['category'], fields,
        order.get('elder_profile_complete', True), evidence,
    ])


def restore_direct_receipt(job_id: int, response_body: str, verification_note: str) -> bool:
    data=response_body.encode('utf-8')
    if not data or len(data)>2_000_000 or len(verification_note.strip())<12:
        return False
    job=store.job_get(job_id)
    record=store.direct_attempt(job_id)
    if not job or job['state']!='dispatch_unknown' or record.get('stage') not in ('sending','response_received'):
        return False
    path=Path(record.get('receipt_path',''))
    direct_root=(RUNS/'direct').resolve()
    if (not path.is_absolute() or path.parent.resolve()!=direct_root or
            path.name!=f"{job_id}-{record.get('attempt_no')}.body" or path.exists() or path.is_symlink()):
        return False
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+'.restore.tmp')
    with temporary.open('xb') as receipt:
        receipt.write(data)
        receipt.flush()
        os.fsync(receipt.fileno())
    os.replace(temporary,path)
    store.direct_attempt_update(job_id,stage='response_received',manual_received=True,
                                response_sha256=hashlib.sha256(data).hexdigest(),
                                proof=verification_note.strip())
    return store.direct_requeue_receipt(job_id,verification_note)


class AuditWorker(threading.Thread):
    def __init__(self, orders_provider, refresh_orders):
        super().__init__(daemon=True, name='audit-worker')
        self.orders_provider = orders_provider
        self.refresh_orders = refresh_orders
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.scan_while_paused = False
        self.wait_for_direct = False
        self.waiting_reason = ''
        self.runs = RUNS
        self.last_scan = 0.0
        self.last_error = ''
        self.current_job = None
        self.last_finished = None
        self.executor_mode = ''

    # ---------- 主循环 ----------

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                config = audit_core.load_config()
                now = time.monotonic()
                if now - self.last_scan >= float(config.get('scan_seconds', 5)):
                    self.last_scan = now
                    self.scan(config)
                with recovery.lane() as active:
                    if active and self.process_next(config):
                        continue
                self.last_error = ''
            except Exception as exc:  # 队列本身不应因单次异常退出
                self.last_error = repr(exc)
            self.stop_event.wait(1.0)

    def process_next(self, config):
        if store.setting_get(store.QUEUE_PAUSED, '0') == '1':
            return False
        if not recovery.lane_ready():
            return False
        if self.wait_for_direct:
            self.waiting_reason = ''
            try:
                audit_core.api_key(config)
            except (RuntimeError, OSError, IndexError):
                self.waiting_reason = '等待配置模型密钥'
                return False
            if not store.job_counts().get('queued'):
                return False
            if not audit_core.api_reachable(config):
                self.waiting_reason = '等待模型服务连接'
                return False
        job = store.job_claim()
        if job:
            try:
                self.execute(job, config)
            except Exception:
                # Any failure before the guarded section leaves the job running.
                # lane_ready accounts for bound vs unbound crashes on the next tick.
                self.current_job = None
                raise
            return True
        return recovery.recover_one(config, self.runs, self.refresh_orders)

    def stop(self) -> None:
        self.stop_event.set()

    # ---------- 自动发现 ----------

    def scan(self, config: dict) -> None:
        if store.setting_get(store.QUEUE_PAUSED, '0') == '1':
            if self.scan_while_paused:
                self.refresh_orders()
            return
        batch_flow.reconcile(config)
        orders = self.refresh_orders()
        auto = store.setting_get('auto_enabled', '0' if batch_flow.ROOT is not None else '1') == '1'
        if batch_flow.ROOT is not None and reset_scan(orders, config, auto):
            return
        quiet = float(config.get('quiet_seconds', 30))
        for order_id, order in orders.items():
            if order.get('batch_id') and batch_flow.ROOT is not None:
                pending = batch_flow.ROOT / 'pending' / order['batch_id']
                if pending.is_dir() and batch_flow.intake.locked(pending):
                    continue
            if order.get('category_conflict'):
                continue
            if order.get('archived') or order.get('local_only'):
                continue
            if not order.get('elder_profile_complete', True):
                continue
            fp = batch_flow.fingerprint(order, config)
            if store.has_version(order_id, fp) or store.job_active(order_id, fp):
                continue
            if not auto:
                continue
            # 仅升级提示词时，不把已审过的同一份材料自动再送一次。
            if any(store.has_version(order_id, batch_flow.fingerprint(order, config, prompt_signature=sha[:16]))
                   for sha in audit_core.historical_recipes(order['category'])):
                continue
            if not order['photos_ready']:
                message = (f"缺少照片（开始 {len(order['image_paths']['开始'])} 张，"
                           f"结束 {len(order['image_paths']['结束'])} 张），等待材料，未执行模型审核")
                version_no = store.version_add(
                    order_id, source='auto', status='insufficient', fingerprint=fp, error=message,
                    model=config['model'], prompt_sha=audit_core.prompt_sha(order['category']),
                    photo_counts={'开始': len(order['image_paths']['开始']),
                                  '结束': len(order['image_paths']['结束'])},
                )
                store.job_enqueue(order_id, fp, 'auto', state='waiting_material',
                                  message=message, version_no=version_no)
                continue
            newest = catalog.newest_mtime(order)
            if newest and time.time() - newest < quiet:
                continue  # 照片可能仍在上传，等稳定后再审
            store.job_enqueue(order_id, fp, 'auto', material_id=material_key(order))

    # ---------- 任务执行 ----------

    def execute(self, job: dict, config: dict) -> None:
        self.current_job = job
        raw=''
        self.bound = None
        self.zero_possible = False
        self.last_error = ''
        source = self.refresh_orders
        try:
            order = source().get(job['order_id'])
        except (OSError, ValueError, KeyError) as exc:
            store.job_finish(job['id'], 'failed', message='读取当前订单材料失败，未提交推理：'+str(exc))
            self.current_job = None
            return
        if not order:
            store.job_finish(job['id'], 'failed', message='订单不存在或已从数据源移除')
            self.current_job = None
            return
        if not order.get('elder_profile_complete', True):
            store.job_finish(job['id'], 'failed', message='老人档案不完整，等待补档，未提交推理')
            self.current_job = None
            return
        if order.get('category_conflict'):
            store.job_finish(job['id'], 'failed', message=order.get('category_conflict_detail') or '订单类别与照片目录类别冲突，等待人工确认，未提交推理')
            self.current_job = None
            return
        if order.get('local_only') and job['reason'] != 'manual':
            store.job_finish(job['id'], 'failed', message='仅本地导入；请单笔或勾选审核')
            self.current_job = None
            return
        start, end = order['image_paths']['开始'], order['image_paths']['结束']
        try:
            fp = batch_flow.fingerprint(order, config)
            material_fp = material_key(order)
        except (OSError, ValueError, KeyError) as exc:
            store.job_finish(job['id'], 'failed', message='订单材料已移除或不可读取，未提交推理：'+str(exc))
            self.current_job = None
            return
        if job['input_fingerprint'] != fp or (batch_flow.ROOT is not None and order.get('archived')
                                              and job['reason'] != 'manual' and not approved_reset_job(job)):
            store.job_finish(job['id'], 'failed', message='原批次材料已变化，未提交推理')
            self.current_job = None
            return
        if not start or not end:
            message = f"缺少照片（开始 {len(start)} 张，结束 {len(end)} 张），未执行模型审核"
            version_no = store.version_add(
                order['order_id'], source=job['reason'], status='insufficient', fingerprint=fp,
                error=message, model=config['model'], prompt_sha=audit_core.prompt_sha(order['category']),
                photo_counts={'开始': len(start), '结束': len(end)},
            )
            store.job_finish(job['id'], 'waiting_material', message=message, version_no=version_no)
            self.current_job = None
            return
        try:
            # A confirmed pre-send retry stays on its original bridge, never an alternate API.
            if store.setting_get(recovery.PREFIX + str(job['id']), ''):
                config = dict(config, executor='bridge')
            direct = store.direct_attempt(job['id'])
            if direct.get('stage') == 'response_received':
                receipt = Path(direct.get('receipt_path',''))
                if not receipt.is_file() or receipt.is_symlink():
                    raise RuntimeError('模型已返回，但本地回执文件不可读')
                result, raw, usage = audit_core.parse_api_body(receipt.read_bytes())
            else:
                result, raw, usage = self.run_model(order, start, end, config, job_id=job['id'])
            fresh=source().get(job['order_id'])
            changed=(not fresh or batch_flow.fingerprint(fresh,config)!=fp or
                     material_key(fresh)!=material_fp)
            if batch_flow.ROOT is not None:
                changed=changed or bool(fresh and fresh.get('archived') and
                                        job['reason']!='manual' and not approved_reset_job(job))
            if changed:
                store.job_finish(job['id'],'failed',
                                 message='审核期间订单材料发生变化，未将旧回执写为当前审核结果')
                return
            if self.bound:
                recovery.accept(job, self.bound, config, RUNS, fresh)
                self.last_finished = {'order_id': job['order_id'], 'at': time.time()}
                return
            errors = audit_core.validate_round4(result, {'开始': len(start), '结束': len(end)}, aligned=True,
                                                expected_version=audit_core.CURRENT_OUTPUT_VERSION)
            if errors:
                raise ValueError('Schema 校验失败: ' + '; '.join(errors))
            version_no = store.job_succeed_with_version(
                job['id'], order_id=order['order_id'], source=job['reason'], fingerprint=fp,
                result=result, raw=raw, model=config['model'], prompt_sha=audit_core.prompt_sha(order['category']),
                photo_counts={'开始': len(start), '结束': len(end)}, usage=usage,
            )
            self.last_finished = {'order_id': order['order_id'], 'version_no': version_no, 'at': time.time()}
        except DirectNotSent as exc:
            store.job_finish(job['id'], 'failed', message=str(exc))
            self.last_error = str(exc)
        except DirectUnknown as exc:
            record = store.direct_attempt(job['id'])
            store.direct_attempt_update(job['id'], stage='sending', error=str(exc))
            store.job_finish(job['id'], 'dispatch_unknown',
                             message='直连请求可能已送达，已停止自动重试。'+str(exc))
            self.last_error = str(exc)
        except BridgeHold as exc:
            # 不把传输问题写成新审核结论；同一份材料由原任务占位。
            if self.bound:
                recovery.park(job, exc.state, '等待检查本次派单与回执', preflight=self.zero_possible)
            else:
                store.job_finish(job['id'], exc.state, message=str(exc))
        except Exception as exc:
            if self.bound:
                if isinstance(exc, ReceiptRejected):
                    recovery.reject(job, self.bound, config, RUNS, source().get(job['order_id']), exc)
                    self.last_error = str(exc)
                    return
                message = str(exc) if isinstance(exc, recovery.Stop) else '执行或回执校验异常'
                recovery.park(job, 'dispatch_unknown', message, hard=not isinstance(exc, recovery.sqlite3.OperationalError))
                return
            message = str(exc) or exc.__class__.__name__
            direct = store.direct_attempt(job['id'])
            if direct.get('stage') == 'response_received':
                finished = store.job_get(job['id'])
                if finished and finished['state'] == 'succeeded':
                    return
                if isinstance(exc, recovery.sqlite3.Error):
                    self.last_error = '模型回执已保存，等待本地数据库恢复后完成写入'
                    return
                version_no = store.job_fail_with_version(
                    job['id'], order_id=order['order_id'], source=job['reason'], fingerprint=fp,
                    error=message, raw=getattr(exc,'raw_text',raw), model=config['model'],
                    prompt_sha=audit_core.prompt_sha(order['category']),
                    photo_counts={'开始': len(start), '结束': len(end)},
                )
            elif direct.get('stage') == 'sending':
                store.job_finish(job['id'], 'dispatch_unknown',
                                 message='直连请求可能已送达，已停止自动重试。请核实原请求。')
                self.last_error = message
                return
            elif direct.get('stage') == 'prepared':
                store.direct_attempt_update(job['id'], stage='not_sent', error=message)
                store.job_finish(job['id'], 'failed', message='请求尚未发送：'+message)
                self.last_error = message
                return
            else:
                version_no = store.version_add(
                    order['order_id'], source=job['reason'], status='failed', fingerprint=fp,
                    error=message[:2000], raw=getattr(exc,'raw_text',raw), model=config['model'],
                    prompt_sha=audit_core.prompt_sha(order['category']),
                    photo_counts={'开始': len(start), '结束': len(end)},
                )
                store.job_finish(job['id'], 'failed', message=message, version_no=version_no)
            self.last_error = message
        finally:
            self.current_job = None

    def run_model(self, order: dict, start: list[Path], end: list[Path], config: dict,
                  *, job_id: int | None = None) -> tuple[dict, str, dict]:
        recovery.require_lane()
        mode = config.get('executor', 'auto')
        if mode == 'auto':
            if audit_core.api_reachable(config):
                mode = 'direct'
            elif (config.get('bridge') or {}).get('enabled'):
                mode = 'bridge'
            else:
                raise RuntimeError(
                    '当前运行环境无法访问 GB10 审核 API（127.0.0.1:8001 仅 GB10 本机可达）。'
                    '请将本 Demo 部署在 GB10 上运行，或在 config.json 中启用 rdterm 桥接。'
                )
        self.executor_mode = mode
        if mode == 'direct':
            if job_id is not None:
                direct_dir = self.runs / 'direct'
                direct_dir.mkdir(parents=True, exist_ok=True)
                attempt_no = int(store.direct_attempt(job_id).get('attempt_no',0))+1
                receipt_path = direct_dir / f'{job_id}-{attempt_no}.body'
                store.direct_prepare(job_id, str(receipt_path))

            def on_stage(stage):
                if job_id is not None and stage == 'sending':
                    store.direct_attempt_update(job_id, stage='sending')

            def on_response(data):
                if job_id is None:
                    return
                record = store.direct_attempt(job_id)
                path = Path(record['receipt_path'])
                temporary = path.with_suffix(path.suffix+'.tmp')
                path.parent.mkdir(parents=True, exist_ok=True)
                with temporary.open('wb') as receipt:
                    receipt.write(data)
                    receipt.flush()
                    os.fsync(receipt.fileno())
                os.replace(temporary, path)
                store.direct_attempt_update(job_id, stage='response_received',
                                            response_sha256=hashlib.sha256(data).hexdigest())

            try:
                key = audit_core.api_key(config)
                return audit_core.call_api(config, key, audit_core.build_prompt(order['category']),
                                           order['order_id'], start, end, category=order['category'],
                                           on_stage=on_stage, on_response=on_response)
            except audit_core.RequestNotSentError as exc:
                if job_id is not None:
                    store.direct_attempt_update(job_id, stage='not_sent', error=str(exc))
                raise DirectNotSent(str(exc)) from exc
            except Exception as exc:
                if job_id is None:
                    raise
                record = store.direct_attempt(job_id)
                if record.get('stage') == 'sending':
                    raise DirectUnknown('未收到可核验回执；请先核对 GB10 请求记录。') from exc
                if record.get('stage') in ('prepared','retry_authorized'):
                    store.direct_attempt_update(job_id, stage='not_sent', error=str(exc))
                    raise DirectNotSent('请求尚未发送：'+str(exc)) from exc
                raise
        if mode == 'bridge':
            return self.run_bridge(order, start, end, config)
        raise RuntimeError(f'未知审核执行通道: {mode}')

    # ---------- rdterm 桥接 ----------

    def run_bridge(self, order: dict, start: list[Path], end: list[Path], config: dict) -> tuple[dict, str, dict]:
        recovery.require_lane()
        bridge = config.get('bridge') or {}
        if not bridge.get('enabled'):
            raise RuntimeError('rdterm 桥接未启用')
        job_dir = RUNS / uuid4().hex
        job_dir.mkdir(parents=True, exist_ok=False)
        bundle = job_dir / 'bundle.zip'
        manifest = {
            'task_id': job_dir.name,
            'order_id': order['order_id'],
            'category': order['category'],
            'prompt': audit_core.build_prompt(order['category']),
            'model': config['model'],
            'api_url': bridge.get('api_url') or config['api_url'],
            'api_key_file': bridge.get('api_key_file', ''),
            'max_tokens': int(config.get('max_tokens', 2600)),
            'photos': {'开始': [p.name for p in start], '结束': [p.name for p in end]},
        }
        with zipfile.ZipFile(bundle, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('job.json', json.dumps(manifest, ensure_ascii=False, indent=2))
            zf.write(HERE / 'bridge' / 'remote_job.py', 'remote_job.py')
            for phase, files in (('开始', start), ('结束', end)):
                for path in files:
                    zf.write(path, f'photos/{phase}/{path.name}')
        self.bound = recovery.bind(self.current_job, job_dir, config)
        recovery.identity(self.current_job, self.bound, config, RUNS, order)
        result_path = job_dir / 'result.json'
        command = [
            sys.executable,
            str(HERE / 'bridge' / 'rdterm_job.py'),
            '--bundle', str(bundle),
            '--result', str(result_path),
            '--config', str(audit_core.CONFIG_FILE),
            '--job-dir', str(job_dir),
        ]
        try:
            completed = subprocess.run(command, capture_output=True, timeout=float(bridge.get('timeout_seconds', 900)))
            self.zero_possible = completed.returncode == 1
        except (subprocess.TimeoutExpired, OSError):
            pass  # 已经原子落盘的回传结果优先，不按子进程退出码重复派单。
        if not result_path.exists():
            phase = job_dir / 'bridge.state'
            if not phase.exists():
                raise BridgeHold('dispatch_unknown', job_dir.name)
            self.zero_possible = False
            state = phase.read_text(encoding='ascii')
            raise BridgeHold('return_pending' if state == 'return_pending' else 'dispatch_unknown', job_dir.name)
        self.zero_possible = False
        receipt_text = result_path.read_text(encoding='utf-8', errors='replace')
        try:
            payload = json.loads(receipt_text)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ReceiptRejected('已收到远端回执，但回执 JSON 格式无效', receipt_text) from exc
        if payload.get('task_id') != job_dir.name:
            raise BridgeHold('dispatch_unknown', job_dir.name)
        if payload.get('status') != 'success':
            raise ReceiptRejected('远端已明确返回失败回执：'+str(payload.get('error') or '模型结果无效'),
                                  payload.get('raw') if isinstance(payload.get('raw'),str) else receipt_text)
        raw = payload.get('raw')
        result = payload.get('result')
        if not isinstance(raw,str) or not isinstance(result,dict) or not isinstance(payload.get('usage',{}),dict):
            raise ReceiptRejected('已收到远端成功回执，但必要字段缺失',
                                  raw if isinstance(raw,str) else receipt_text)
        try:
            parsed = audit_core.parse_json_response(raw)
        except (ValueError,TypeError) as exc:
            raise ReceiptRejected('已收到远端回执，但模型原始 JSON 无效',raw) from exc
        if parsed != result:
            raise ReceiptRejected('已收到远端回执，但原始 JSON 与结果字段不一致',raw)
        return result, raw, payload.get('usage') or {}

    # ---------- 状态 ----------

    def status(self) -> dict:
        config = audit_core.load_config()
        counts = store.job_counts()
        return {
            'running_job': self.current_job,
            'bridge_lane': recovery.PROTOCOL,
            'model_contract': audit_core.screening.VERSION,
            'last_error': self.last_error,
            'last_finished': self.last_finished,
            'last_scan_epoch': self.last_scan,
            'executor': self.executor_mode or config.get('executor', 'auto'),
            'waiting_reason': self.waiting_reason,
            'api_reachable': (None if self.wait_for_direct or store.setting_get(store.QUEUE_PAUSED, '0') == '1'
                              else audit_core.api_reachable(config, timeout=0.5)),
            'bridge_enabled': bool((config.get('bridge') or {}).get('enabled')),
            'counts': counts,
        }
