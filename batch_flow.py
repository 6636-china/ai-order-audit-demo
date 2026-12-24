'''Opt-in local batch intake. One writer; pending packages are atomically published by the source.'''
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from zipfile import BadZipFile

import time
import intake
import audit_core
import catalog
import store

# Work from the same root in both start_demo.bat and uvicorn direct launch.
def data_root():
    configured = os.environ.get('DEMO_BATCH_ROOT')
    if configured:
        candidate = Path(configured).expanduser()
        if not candidate.is_absolute() or not candidate.is_dir() or candidate.name != 'datas':
            raise ValueError('DEMO_BATCH_ROOT 必须指向可访问的本机 datas 批次目录')
        return candidate
    configured = os.environ.get('DEMO_ROOT')
    if not configured:
        base = catalog.ROOT
        candidate = base if base.name == 'datas' else base / 'datas'
        return candidate if candidate.is_dir() else None
    base = Path(configured).expanduser()
    if not base.is_absolute() or not base.is_dir():
        raise ValueError('DEMO_ROOT 配置的目录不存在或不可访问')
    candidate = base if base.name == 'datas' else base / 'datas'
    if candidate.is_dir():
        return candidate
    if candidate.exists() or base.name == 'datas':
        raise ValueError('已配置的批次目录结构异常，未回退到旧版平铺模式')
    return None  # 显式配置的旧版根目录没有 datas 时，才使用平铺模式。

# Standalone scans read exports in place. Only the legacy batch pipeline moves files.
STANDALONE = bool(os.environ.get('AUDIT_DATA_ROOT')) or not (
    os.environ.get('DEMO_BATCH_ROOT') or os.environ.get('DEMO_ROOT'))
ROOT = None if STANDALONE else data_root()
LOCK = threading.RLock()
ORDERS, PEOPLE, PICS = '服务订单详情.xlsx', '老人信息.xlsx', '服务图片'
FIELDS = ['batch_id', 'order_id', 'version', 'status', 'saved_at', 'directory']
PREFIX = 'batch-flow:v1:'
LOG = logging.getLogger(__name__)


def safe(path):
    if (path.resolve(strict=True) != path or path.is_symlink() or path.is_junction() or
            getattr(path.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400):
        raise ValueError('批次路径异常')
    return path


def roots():
    if not ROOT.is_absolute() or ROOT.name != 'datas' or os.name != 'nt':
        raise ValueError('批次模式须使用 Windows 本机 datas 绝对路径')
    safe(ROOT)
    if ROOT.drive.startswith(chr(92)) or store.DB.resolve().is_relative_to(ROOT):
        raise ValueError('请使用本机目录并分离审单库')
    try:
        pending, processed = safe(ROOT/'pending'), safe(ROOT/'processed')
    except OSError as exc:
        raise ValueError('已配置的批次目录缺少 pending/processed 或不可访问') from exc
    if not pending.is_dir() or not processed.is_dir() or pending.stat().st_dev != processed.stat().st_dev:
        raise ValueError('批次目录须同盘')
    return pending, processed


def valid_id(key):
    # No separators, formula prefixes, whitespace or relative names in ledger keys.
    return bool(re.fullmatch(r'[A-Za-z0-9一-龥][A-Za-z0-9一-龥._-]{0,119}', key)) and not key.endswith('.')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     default=str, separators=(',', ':')).encode()).hexdigest()


def file_sha(path):
    h = hashlib.sha256()
    with safe(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def manifest(folder, *, check_ready=False):
    # Keep historical bytes and digest ordering unchanged; don't follow links or arbitrary depths.
    sheets, pics = intake.layout(folder, safe)
    entries = []
    quiet = float(audit_core.load_config().get('quiet_seconds',30)) if check_ready else 0
    now = time.time()
    def visit(path):
        safe(path)
        key = path.relative_to(folder)
        parts = key.parts
        image = len(parts)==5
        if path in sheets:
            pass
        elif parts[0]!=pics.name or len(parts)>5 or (len(parts)>=4 and parts[3] not in intake.STAGES):
            raise intake.Problem('照片目录应为 类别/订单号/开始或结束/照片')
        elif path.is_dir() and len(parts)<=4:
            entries.append((key.as_posix(), None))
            for child in sorted(path.iterdir()):
                visit(child)
            return
        elif not image or path.suffix.lower() not in catalog.EXTS or not path.is_file() or path.stat().st_nlink!=1:
            raise intake.Problem('照片目录层级或文件格式不符')
        stat = path.stat()
        if not stat.st_size or (quiet and now-stat.st_mtime<quiet):
            raise intake.Problem(intake.WAIT)
        if image and check_ready:
            intake.usable_image(path)
        entries.append((key.as_posix(), file_sha(path)))
    for path in sorted([*sheets,pics]):
        visit(path)
    return digest(entries)


def package(folder, archived, *, verify_manifest=False):
    if intake.locked(folder):
        raise intake.Problem(intake.WAIT)
    safe(folder)
    if not valid_id(folder.name) or not folder.is_dir():
        raise intake.Problem('批次名称无效')
    legacy = archived and not verify_manifest and all((folder/n).exists() for n in (ORDERS, PEOPLE, PICS))
    if legacy:
        # Do not reinterpret the old people sheets, rows, types or material hashes.
        stamp = None
        pics = safe(folder/PICS)
        people = intake.index_people(catalog.read_sheet(safe(folder/PEOPLE)))
        rows = catalog.read_sheet(safe(folder/ORDERS))
        key = '订单号' if rows and '订单号' in rows[0] else '订单编号'
        local = False
        for cat in pics.iterdir():
            for d in safe(cat).iterdir():
                for phase in safe(d).iterdir():
                    if safe(phase).name not in intake.STAGES or not phase.is_dir():
                        raise ValueError('历史照片阶段目录异常')
                    for image in phase.iterdir():
                        if not safe(image).is_file():
                            raise ValueError('历史照片目录层级异常')
    else:
        stamp = manifest(folder, check_ready=not archived)
        sheets, pics = intake.layout(folder,safe)
        (source,key,rows), attached = intake.tables(sheets)
        local = not (source.name==ORDERS and key=='订单号' and pics.name==PICS
                     and attached and attached[0].name==PEOPLE)
        people = intake.index_people(attached[2]) if attached else None
        codes = {catalog.text(r.get('被服务人编码')) for r in rows}
        if not rows or '' in codes:
            raise intake.Problem('订单表为空或缺少被服务人编码')
        if not archived or people is None:
            snapshot = digest([folder.name,stamp]) if archived else None
            people = intake.resolve(codes,people,snapshot=snapshot)
    photos = {}
    for cat in safe(pics).iterdir():
        if not safe(cat).is_dir():
            raise intake.Problem('缺少服务类别目录')
        for d in cat.iterdir():
            if not safe(d).is_dir() or d.name in photos:
                raise intake.Problem('照片目录中订单号重复或无效')
            photos[d.name] = (cat.name, d)
    orders = {}
    for row in rows:
        oid = catalog.text(row.get(key))
        code = catalog.text(row.get('被服务人编码'))
        if not valid_id(oid) or oid in orders:
            raise intake.Problem('订单号缺失、无效或重复')
        if code not in people:
            raise intake.Problem('订单关联的用户编码缺失，等待补档')
        row_category = catalog.text(row.get('服务类别'))
        photo_category, d = photos.pop(oid, (row_category or '未分类', None))
        category_conflict = bool(row_category and photo_category != '未分类' and
                                 normalize_category(row_category) != normalize_category(photo_category))
        category = photo_category if d and row_category and not category_conflict else (row_category or photo_category)
        order = catalog._build(oid, row, category, d, people)
        order.update(photo_category=photo_category, category_conflict=category_conflict)
        if category_conflict:
            order['category_conflict_detail'] = f'订单表：{row_category}；照片目录：{photo_category}'
        for stage, paths in order['image_paths'].items():
            for p in paths:
                safe(p)
        order.update(batch_id=folder.name, archived=archived, input_row=digest([row,people[code]]))
        if not archived:
            order.update(local_only=local,uses_master=not attached)
        orders[oid] = order
    if not orders or photos:
        raise intake.Problem('订单表为空或照片目录没有对应订单')
    if not archived and (intake.locked(folder) or manifest(folder) != stamp):
        raise intake.Problem(intake.WAIT)
    return orders, stamp


def normalize_category(value):
    value = catalog.text(value).replace('（社区养老）', '').replace('（社区居家）', '')
    return re.sub(r'\s+', '', value)


def fingerprint(order, config, *, prompt_signature=None):
    if not order.get('batch_id'):
        return audit_core.fingerprint(order, catalog.photo_signature(order), config, prompt_signature=prompt_signature)
    images = [[phase, path.name, file_sha(path)] for phase, paths in order['image_paths'].items()
              for path in paths]
    return digest([order['batch_id'], order['order_id'], order['input_row'], order['category'],
                   images, config['model'], prompt_signature or audit_core.prompt_sha(order['category'])])


def journal():
    with closing(store.connect()) as conn:
        pairs = conn.execute('SELECT key,value FROM settings WHERE key GLOB ?', (PREFIX+'*',))
        records = {key[len(PREFIX):]: json.loads(data) for key,data in pairs}
    if not all(valid_id(k) and isinstance(records[k], dict) for k in records):
        raise ValueError('批次登记标识异常')
    return records


def historical(processed, records):
    output = {}
    for path in sorted(processed.iterdir()):
        if path.name.startswith('.') or not path.is_dir():
            continue
        safe(path)
        rec=records.get(path.name)
        if rec is not None and isinstance(rec.get('stamp'),str) and rec['stamp']:
            if manifest(path)!=rec['stamp']:
                raise ValueError('已归档批次的材料与登记摘要不一致')
            orders, _ = package(path, True, verify_manifest=True)
        else:
            # 旧批次没有摘要时只走兼容读取，并明确标记为未核验归档。
            if rec is not None and 'stamp' in rec and rec['stamp'] not in (None,''):
                raise ValueError('已登记批次的完整性摘要格式异常')
            if not all((path/name).exists() for name in (ORDERS, PEOPLE, PICS)):
                if rec is not None:
                    raise ValueError('已登记旧批次缺少标准材料')
                continue
            orders, _ = package(path, True)
            for order in orders.values():
                order['archive_integrity_missing']=True
        if output.keys() & orders.keys():
            raise ValueError('历史批次订单号冲突，停止扫描')
        meta = records.get(path.name, {})
        versions = {oid: v for oid,v,_,_ in meta.get('rows', [])}
        for oid, order in orders.items():
            if oid in versions:
                order['archived_version'] = versions[oid]
            else:
                order['legacy_archive'] = True
        output.update(orders)
    return output


def pending_batches(pending, processed, records, archived=None, notices=None):
    if archived is None:
        archived = historical(processed, records)
    candidates = []
    occupied, conflicts = set(archived), set()
    def report(folder,why):
        if notices is not None:
            notices.append({'batch':folder.name, 'reason':why})
    for path in sorted(pending.iterdir()):
        if path.name.startswith('.') or not path.is_dir():
            continue
        try:
            if intake.locked(path):
                report(path, intake.WAIT)
                continue
        except OSError:
            report(path, intake.WAIT)
            continue
        if os.path.lexists(processed/path.name) or records.get(path.name, {}).get('state') == 'moved':
            report(path,'与已归档批次同名')
            continue
        try:
            orders, stamp = package(path, False)
        except intake.Problem as exc:
            report(path,str(exc))
            continue
        except (OSError,BadZipFile):
            report(path,intake.WAIT)
            continue
        except (ValueError, KeyError, StopIteration, RuntimeError):
            report(path,'批次路径异常或格式不可读')
            continue
        conflicts.update(occupied.intersection(orders))
        occupied.update(orders)
        candidates.append((path, orders, stamp))
    for path, orders, stamp in candidates:
        if conflicts.intersection(orders):
            report(path,'存在跨批次重复订单号，整批等待核对')
            continue
        yield path, orders, stamp


_report = {}


def intake_status():
    with LOCK:
        return dict(_report)


def load_orders():
    if ROOT is None:
        return catalog.load_orders()
    with LOCK:
        pending, processed = roots()
        records = journal()
        output = historical(processed, records)
        notices, stamps = [], []
        for path, orders, stamp in pending_batches(pending, processed, records, output, notices):
            output.update(orders)
            stamps.append((path.name,stamp))
        _report.update(notices=notices, local_only=sum(bool(o.get('local_only')) for o in output.values()),
                       revision=digest([sorted(output),stamps,notices]))
        return output


def visible(order, version):
    # A previous batch may share the same upstream ID. Never show its result on fresh material.
    if not version:
        return version
    if order.get('archive_integrity_missing'):
        # 旧归档缺少基线，只接受由本批实际任务生成的历史 R3 或当前 R3-统一审次。
        if (version.get('status') not in ('success','failed') or
                audit_core.recipe_label(order['category'],version) not in ('R3','R3-统一') or
                not store.version_has_job(order['order_id'],version['version_no'],version['input_fingerprint'],
                                          'succeeded' if version['status']=='success' else 'failed')):
            return None
    if not order.get('elder_profile_complete', True):
        return None
    if version.get('prompt_sha') and version.get('model'):
        # Recompute material identity with the saved recipe: a prompt upgrade
        # must not hide old archives or attach them to different photographs.
        try:
            fp=fingerprint(order,{'model':version['model']},prompt_signature=version['prompt_sha'])
        except (OSError,ValueError):
            return None
        return version if fp==version['input_fingerprint'] else None
    return version if fingerprint(order, audit_core.load_config())==version['input_fingerprint'] else None


def for_version(current, version):
    if ROOT is None or not version:
        return current
    if all(path.is_file() for paths in current['image_paths'].values() for path in paths):
        if not visible(current, version):
            return None
        return current
    fresh = load_orders().get(current['order_id'])
    if fresh and visible(fresh, version):
        return fresh
    return None


def successful(oid, number, fp):
    saved = store.version_get(oid, number)
    return bool(saved and saved['status']=='success' and saved['finished_at'] and
                saved['input_fingerprint']==fp and isinstance(saved['result'], dict) and
                not audit_core.validate_round4(saved['result']))


def write_ledger(records):
    rows = [[name, oid, str(version), 'success', when, 'processed/'+name]
            for name, rec in sorted(records.items()) if rec['state']=='moved'
            for oid, version, fp, when in rec['rows']]
    if not rows:
        return
    path = ROOT/'orders.csv'
    text = io.StringIO(newline='')
    writer = csv.writer(text)
    writer.writerows([FIELDS, *rows])
    data = text.getvalue().encode('utf-8-sig')
    if os.path.lexists(path):
        previous = safe(path).read_bytes()
        if previous == data:
            return
        old = list(csv.reader(io.StringIO(previous.decode('utf-8-sig'))))
        if not old or old[0] != FIELDS or any(r not in rows for r in old[1:]):
            raise ValueError('台账存在未知记录，不覆盖')
    with tempfile.NamedTemporaryFile(dir=ROOT, prefix='.orders-', delete=False) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    try:
        os.replace(out.name, path)
    finally:
        Path(out.name).unlink(missing_ok=True)


def reconcile(config):
    if ROOT is None:
        return
    with LOCK:
        pending, processed = roots()
        records = journal()
        for name, rec in records.items():
            dest = processed/name
            if rec['state']=='ready' and not (pending/name).exists() and dest.is_dir():
                if intake.locked(dest):
                    continue
                if manifest(dest) != rec['stamp'] or not all(successful(*row[:3]) for row in rec['rows']):
                    raise ValueError('迁移凭据不匹配，暂停登记')
                rec['state'] = 'moved'
                store.setting_set(PREFIX+name, json.dumps(rec))
        for path, orders, stamp in pending_batches(pending, processed, records):
            if intake.locked(path):
                continue
            rows = []
            for oid, order in sorted(orders.items()):
                if not order['photos_ready']:
                    break
                fp = fingerprint(order, config)
                saved = store.version_latest(oid)
                if not saved or not successful(oid, saved['version_no'], fp) or store.job_active(oid, fp):
                    break
                rows.append([oid, saved['version_no'], fp, saved['finished_at']])
            else:
                if intake.locked(path):
                    continue
                if any(o.get('uses_master') for o in orders.values()):
                    intake.freeze(orders,digest([path.name,stamp]))
                rec = dict(state='ready', stamp=stamp, rows=rows)
                store.setting_set(PREFIX+path.name, json.dumps(rec))
                dest = processed/path.name
                if os.path.lexists(dest) or intake.locked(path) or manifest(path) != stamp:
                    continue
                path.rename(dest)  # Windows 同盘，不用 replace、不回退复制/删除。
                if manifest(dest) != stamp:
                    raise ValueError('迁移前后摘要不同，不登记')
                rec['state'] = 'moved'
                store.setting_set(PREFIX+path.name, json.dumps(rec))
                records[path.name] = rec
        if any(rec['state']=='moved' for rec in records.values()):
            write_ledger(records)
