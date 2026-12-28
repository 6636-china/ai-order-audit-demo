"""AI 养老服务订单辅助审单 Demo：浏览、复核、审核任务与版本。"""
from __future__ import annotations

import asyncio
import csv
import json
import zipfile
import io
import os
import sqlite3
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from starlette.datastructures import UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

# Select disposable paths before importing modules that bind their paths at import time.
_preview = None
if __name__ == '__main__':
    import argparse
    import tempfile

    parser = argparse.ArgumentParser()
    parser.add_argument('--history-preview', type=Path, metavar='DB', help='只读预览历史平台审核库')
    parser.add_argument('--batch', type=Path, action='append', help='订单批次目录，可重复指定')
    parser.add_argument('--port', type=int, default=8010)
    args = parser.parse_args()
    if bool(args.history_preview) != bool(args.batch):
        parser.error('--history-preview 和 --batch 需要一起使用')
    if args.history_preview:
        _preview = tempfile.TemporaryDirectory(prefix='audit-history-')
        temp = Path(_preview.name)
        os.environ.update(DEMO_DB=str(temp / 'view.sqlite3'), AUDIT_DATA_ROOT=str(temp / 'datas'),
                          DEMO_RUNS=str(temp / 'runs'), DEMO_ARCHIVE=str(temp / 'archive'),
                          AUDIT_EXECUTOR='direct')

from audit import (
    bridge_recovery, audit_core, home_summary, screening, screening_legacy,
    catalog, batch_flow, store, standalone,
)
from audit.worker import RUNS, AuditWorker, material_key, restore_direct_receipt

HERE = Path(__file__).resolve().parent
ALLOWED = {'审核通过', '确认存在异常', '需要补充材料', '其他问题'}

_orders: dict[str, dict] = {}
_all_orders: dict[str, dict] = {}
_orders_lock = threading.RLock()
_worker: AuditWorker | None = None


def current_orders() -> dict[str, dict]:
    with _orders_lock:
        return _orders


def load_order_source() -> dict[str, dict]:
    global _all_orders
    if hasattr(app.state, 'order_source'):
        return app.state.order_source()
    if app.state.standalone:
        return standalone.scan() | app.state.history
    try:
        data = app.state.samples if offline_demo() else batch_flow.load_orders()
    except FileNotFoundError:
        raise
    except Exception:
        if _all_orders and batch_flow.ROOT is None:  # 订单表可能正被占用写入，沿用上一份快照
            return _all_orders
        raise
    with _orders_lock:
        _all_orders = data
    return data


def refresh_orders() -> dict[str, dict]:
    global _orders
    data = load_order_source()
    deleted = store.deleted_order_ids()
    active = {order_id: order for order_id, order in data.items() if order_id not in deleted}
    with _orders_lock:
        _orders = active
    return active


def refresh_deleted_orders() -> dict[str, dict]:
    data = load_order_source()
    deleted = store.deleted_orders_all()
    return {order_id: dict(order, deleted_at=deleted[order_id])
            for order_id, order in data.items() if order_id in deleted}


def migrate_fingerprints() -> None:
    """输入指纹加入订单字段后，为原始版本补记一次基线，避免把 50 笔历史订单误判为新版本。"""
    if store.setting_get('fingerprint_version') == '2':
        return
    config = audit_core.load_config()
    for order_id, _old in store.initial_fingerprints():
        order = current_orders().get(order_id)
        if order:
            store.set_version_fingerprint(order_id, 1, audit_core.fingerprint(order, catalog.photo_signature(order), config))
    store.setting_set('fingerprint_version', '2')


def import_initial_versions() -> None:
    """把两批 R4 归档导入为 v1，不覆盖任何已有版本。"""
    archive = audit_core.load_archive_results()
    config = audit_core.load_config()
    existing = store.latest_versions()
    for order_id, order in current_orders().items():
        if order_id in existing or order_id not in archive:
            continue
        fp = audit_core.fingerprint(order, catalog.photo_signature(order), config)
        store.version_add(
            order_id, source='initial', status='success', fingerprint=fp, result=archive[order_id],
            model=config['model'], prompt_sha=audit_core.prompt_sha(order['category']),
            photo_counts={'开始': len(order['image_paths']['开始']), '结束': len(order['image_paths']['结束'])},
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _worker
    app.state.standalone = batch_flow.STANDALONE and not offline_demo() and not hasattr(app.state, 'order_source')
    if app.state.standalone:
        audit_core.DEFAULT_CONFIG.update(executor='direct', json_mode='audit.v7')
    if _preview:
        store.init()
        app.state.history = history_preview.load(args.history_preview, args.batch)
        original_root = standalone.ROOT
        standalone.ROOT = history_preview.local_reviews(args.history_preview)
        store.SNAPSHOT_DB = store.DB
        store.DB = standalone.ROOT.parent / 'audit.sqlite3'
    store.init()
    if app.state.standalone:
        # One explicit user action is required on every start.
        store.queue_pause_set(True, sync_auto=True)
    refresh_orders()
    if offline_demo():
        store.setting_set('auto_enabled','0')
        _worker = app.state.demo_worker(current_orders,refresh_orders)
        _worker.seed()
        _worker.start()
        try:
            yield
        finally:
            _worker.stop()
            _worker.join()
        return
    if batch_flow.ROOT is None and not app.state.standalone:
        import_initial_versions()
        migrate_fingerprints()
    def local_orders():
        return {oid: order for oid, order in refresh_orders().items() if oid not in app.state.history}

    _worker = AuditWorker(current_orders, local_orders if _preview else refresh_orders)
    _worker.scan_while_paused = app.state.standalone
    if _preview:
        _worker.wait_for_direct = True
        _worker.runs = store.DB.parent / 'runs'
    _worker.start()
    if not app.state.standalone:
        _home.start()
    try:
        yield
    finally:
        _home.stop()
        _worker.stop()
        if app.state.standalone:
            _worker.join(timeout=None if _preview else 5)
        if _preview:
            standalone.ROOT = original_root
            store.DB, store.SNAPSHOT_DB, store.REVIEW_DB = store.SNAPSHOT_DB, None, None
            app.state.history = {}
            _worker = None


app = FastAPI(title='AI养老服务订单辅助审单', lifespan=lifespan)
app.state.standalone = False
app.state.history = {}


def offline_demo():
    return hasattr(app.state,'samples')


# ---------- 组装视图 ----------

def audit_state(version: dict | None) -> str:
    if not version:
        return '未审核'
    return {'success': '已审核', 'insufficient': '证据不足', 'failed': '审核失败'}.get(version['status'], version['status'])


def screening_view(order, latest, prior=None, active=None, *, historical=False):
    if order.get('category_conflict'):
        return dict(result_format='', visual_status='', process_status='', completion_status='',
                    scene_status='', recipe='', processing='类别待确认', prior_success_no=None,
                    category_conflict=order.get('category_conflict_detail'), display_band=None)
    jobs=(active or {}).get(order['order_id'],{})
    pending=''
    if jobs and not historical:
        config=audit_core.load_config()
        pending=jobs.get(batch_flow.fingerprint(order,config),'')
        # 旧任务只在材料与原提示词指纹都匹配时显示为挂起。
        if not pending:
            for recipe in audit_core.previous_prompt_digests(order['category']):
                old_fp=batch_flow.fingerprint(order,config,prompt_signature=recipe[:16])
                if jobs.get(old_fp) in bridge_recovery.HELD:
                    pending=jobs[old_fp]
                    break
    state=screening.PUBLIC_STATES.get(pending) or audit_state(latest)
    out=dict(result_format='', visual_status='', process_status='', completion_status='',
             scene_status='', recipe=audit_core.recipe_label(order['category'],latest) if latest else '',
             processing=state, prior_success_no=None)
    if not order.get('elder_profile_complete', True):
        out['processing'] = '等待补档'
        out['display_band'] = None
        return out
    if prior and (pending or not latest or latest.get('status')!='success'):
        out['prior_success_no']=prior['version_no']
    if not historical and not order['photos_ready']:
        out['processing']='等待材料'
    elif not pending and latest and latest['status']=='success':
        raw=screening.obj(latest.get('result'))
        if (raw.get('schema_version')==screening.VERSION and
                audit_core.category_version(order['category'],latest)):
            service=screening.obj(raw.get('service_assessment'))
            completion=screening.obj(service.get('completion'))
            scene=screening.obj(raw.get('scene_assessment'))
            review=screening.obj(raw.get('review_summary'))
            out.update(result_format='分项结果',
                       visual_status=screening.text(review.get('status')),
                       process_status=screening.text(service.get('level')),
                       completion_status=screening.text(completion.get('level')),
                       scene_status=screening.text(scene.get('relation_level')))
        else:
            # Historical audit.v4 receipts remain visible in their original read-only layout.
            service=screening_legacy.obj(raw.get('service_evidence_sufficiency'))
            process=screening_legacy.obj(raw.get('service_process'))
            completion=screening_legacy.obj(raw.get('service_completion'))
            scene=screening_legacy.obj(raw.get('scene_relation'))
            out.update(result_format='旧版结果',
                       visual_status=screening.text(raw.get('visual_screening_status')),
                       process_status=screening.text(service.get('level') or process.get('level')),
                       completion_status=screening.text(completion.get('level')),
                       scene_status=screening.text(scene.get('level')))
    out['display_band']=home_summary.display_band(out)
    return out

def summary(order: dict, latest: dict | None, review: dict | None, last_success: dict | None = None, active=None) -> dict:
    latest = batch_flow.visible(order, latest)
    view = screening_view(order,latest,last_success,active)
    return {
        'order_id': order['order_id'], 'category': order['category'],
        **({'history_state': order.get('history_state', '本机导入')} if _preview else {}),
        'photo_category': order.get('photo_category'),
        'category_conflict': bool(order.get('category_conflict')),
        'batch_id': order.get('batch_id'), 'archived': bool(order.get('archived')),
        'archive_integrity_missing': bool(order.get('archive_integrity_missing')),
        'elder_name': order['elder_name'], 'elder_age': order['elder_age'],
        'elder_profile_state': order.get('elder_profile_state', '已匹配'),
        'start_time': order['start_time'], 'end_time': order['end_time'],
        'photos_ready': order['photos_ready'],
        'start_count': len(order['image_paths']['开始']),
        'end_count': len(order['image_paths']['结束']),
        'profile_complete': order.get('elder_profile_complete', True),
        'photo_count': len(order['image_paths']['开始']) + len(order['image_paths']['结束']),
        **view,
        'ai_status': view['visual_status'],  # legacy key remains visual, never combined
        'audit_state': view['processing'],
        'version_no': (latest or {}).get('version_no'),
        'version_source': (latest or {}).get('source'),
        'version_at': (latest or {}).get('created_at'),
        'review': review,
    }


def current_review(order: dict, latest: dict | None):
    """仅在复核记录的版本和材料指纹与当前视图一致时返回记录。"""
    try:
        material = material_key(order)
        current = batch_flow.visible(order, latest)
    except (OSError, ValueError, KeyError):
        return None, None, ''
    version_no = (current or {}).get('version_no')
    return store.review_for(order['order_id'], version_no, material), current, material


def image_payload(order_id: str, order: dict, version=None) -> dict:
    suffix = f'?version={version}' if version and (app.state.standalone or batch_flow.ROOT is not None or hasattr(app.state,'version_source')) else ''
    return {phase: [{'url': f'/api/orders/{quote(order_id)}/images/{quote(phase)}/{i}{suffix}', 'name': p.name}
                    for i, p in enumerate(paths)]
            for phase, paths in order['image_paths'].items()}


# ---------- 页面与数据 ----------

@app.get('/', response_class=HTMLResponse)
def home():
    page=(HERE / 'index.html').read_text(encoding='utf-8')
    if offline_demo():
        page = page.replace('<title>', '<title>离线演示 · ')
        mode = 'offline-demo'
    elif _preview:
        mode = 'history-preview'
    else:
        mode = 'standalone' if app.state.standalone else 'platform'
    return page.replace('<body>', f'<body class="{mode}">')


@app.post('/api/import')
async def import_batch(request: Request, supplement: bool = False):
    if not app.state.standalone:
        raise HTTPException(404, "导入仅供本地独立版使用")
    if request.headers.get("x-audit-action") != "1" or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "无效操作来源")
    length = request.headers.get("content-length", "")
    if not length.isdecimal() or int(length) > standalone.MAX_BYTES + 4 * 1024 * 1024:
        raise HTTPException(413, "每批最多 512 MB")
    async with request.form(max_files=2000, max_fields=2000) as form:
        files = form.getlist("files")
        if not all(isinstance(f, UploadFile) for f in files):
            raise HTTPException(422, "请检查文件格式")
        selected = None
        if "order_id" in form or "material" in form:
            oid, material = form.get("order_id"), form.get("material")
            if not supplement or not isinstance(oid, str) or not isinstance(material, str):
                raise HTTPException(422, "订单补充参数无效")
            selected = (oid, material)
        result = await asyncio.to_thread(standalone.publish, files, form.getlist("times"),
                                         supplement=supplement, selected=selected,
                                         protected=app.state.history)
    active = await asyncio.to_thread(refresh_orders)
    result["in_trash"] = len(set(result["order_ids"]) & store.deleted_order_ids())
    result["visible"] = sum(oid in active for oid in result["order_ids"])
    return result


def selection_token(order, fp, cursor):
    return batch_flow.digest([order['order_id'],order.get('batch_id'),bool(order.get('archived')),fp,cursor])


@app.get('/api/orders')
def list_orders():
    refresh_orders()
    latest = store.latest_versions()
    success = store.latest_success_versions()
    orders = sorted(current_orders().values(), key=lambda o: o['order_id'])
    active = store.active_for_screening()
    cursors = store.review_cursors(o['order_id'] for o in orders)
    config = audit_core.load_config()
    reviewed = store.reviews_all()
    rows = []
    for o in orders:
        oid = o['order_id']
        review = current_review(o, latest.get(oid))[0] if oid in reviewed else None
        item = summary(o, latest.get(oid), review, success.get(oid), active)
        item['has_historical_review'] = oid in reviewed and not review
        try:
            item['selection_token'] = selection_token(o, batch_flow.fingerprint(o, config), cursors[oid])
        except (OSError, ValueError):
            item['selection_token'] = ''
        rows.append(item)
    return rows


@app.get('/api/orders/deleted')
def list_deleted_orders():
    orders = refresh_deleted_orders()
    latest = store.latest_versions()
    success = store.latest_success_versions()
    active = store.active_for_screening()
    rows = []
    for order_id, order in sorted(orders.items()):
        review, _, _ = current_review(order, latest.get(order_id))
        item = summary(order, latest.get(order_id), review, success.get(order_id), active)
        item['has_historical_review'] = bool(store.review_get(order_id) and not review)
        item['deleted_at'] = order['deleted_at']
        item['selection_token'] = ''
        rows.append(item)
    return rows


@app.post('/api/orders/{order_id}/soft-delete')
def soft_delete_order(order_id: str):
    if order_id not in refresh_orders():
        if order_id in refresh_deleted_orders():
            raise HTTPException(409, '订单已在回收站')
        raise HTTPException(404, '订单不存在')
    result = store.soft_delete_order(order_id)
    if not result:
        raise HTTPException(409, '订单状态已变化，请刷新后重试')
    refresh_orders()
    return {'deleted': True, **result}


@app.post('/api/orders/{order_id}/restore')
def restore_deleted_order(order_id: str):
    if order_id not in refresh_deleted_orders():
        raise HTTPException(404, '回收站中没有这个订单')
    if not store.restore_deleted_order(order_id):
        raise HTTPException(409, '订单状态已变化，请刷新后重试')
    refresh_orders()
    return {'restored': True, 'order_id': order_id}


def _overview():
    grouped=home_summary.Counts()
    orders = current_orders()
    latest = store.latest_versions()
    active = store.active_for_screening()
    legacy_results = 0
    audited = 0
    reviews = {}
    reviewed = store.reviews_all()
    categories: dict[str, int] = {}
    ai_statuses: dict[str, int] = {}
    for order in orders.values():
        categories[order['category']] = categories.get(order['category'], 0) + 1
        current=batch_flow.visible(order,latest.get(order['order_id']))
        view=screening_view(order,current,active=active)
        oid = order['order_id']
        if oid in reviewed:
            review, _, _ = current_review(order, latest.get(oid))
            if review:
                reviews[oid] = review
        grouped.add(view,order['order_id'] not in reviews)
        legacy_results+=int(view['result_format']=='旧版结果')
        audited+=int(bool(view['visual_status']))
        state=view['visual_status'] or '未审核'
        ai_statuses[state] = ai_statuses.get(state, 0) + 1
    return {
        'total': len(orders),
        'categories': categories,
        'ai_statuses': ai_statuses,
        'pending_review': len(set(orders) - set(reviews)),
        'reviewed': len(reviews),
        'versions': store.version_count(),
        'audited': audited,
        'legacy_results': legacy_results,
        'jobs': store.job_counts(),
        'auto_enabled': store.setting_get('auto_enabled', '0' if batch_flow.ROOT is not None else '1') == '1',
        'queue_paused': store.setting_get(store.QUEUE_PAUSED, '0') == '1',
    }, grouped


_home=home_summary.Hourly(RUNS/'home_summary.json',lambda:_overview()[1].values)


def summary_view(counts):
    if app.state.standalone:
        return dict(state='disabled', aggregate_hash=home_summary.fingerprint(counts), text='')
    if not offline_demo():
        return _home.view(counts)
    if counts['待复核疑点']:
        text='先核对代购委托与交接单的品名差异，再查看缺少本次服务线索的订单。'
    elif counts['待复核且证据不足']:
        text='优先查看材料能否关联本次服务，区分物品摆放与实际使用，按需补充记录。'
    else:
        text='优先名单已处理，可继续核对其余订单的服务依据与覆盖范围。'
    return dict(state='ready',aggregate_hash=home_summary.fingerprint(counts),text=text,simulated=True)


@app.get('/api/stats')
def stats():
    numbers,grouped=_overview()
    numbers['intake'] = standalone.intake_status() if app.state.standalone else batch_flow.intake_status()
    numbers['executor']=_worker.status() if _worker else {}
    numbers['local_auto'] = bool(_preview)
    numbers['home_summary']=summary_view(grouped.values)
    numbers['home_processing']=grouped.local
    numbers['home_counts']=grouped.values
    return numbers


@app.get('/api/home-summary')
def home_summary_status():
    return summary_view(_overview()[1].values)


@app.get('/api/system')
def system_status():
    config = audit_core.load_config()
    return {
        'auto_enabled': store.setting_get('auto_enabled', '0' if batch_flow.ROOT is not None else '1') == '1',
        'model': config['model'],
        'api_url': config['api_url'],
        'evidence_revision': audit_core.EVIDENCE_REVISION,
        'offline_demo': offline_demo(),
        'evidence_prompt_sha': audit_core.prompt_sha(),
        'scan_seconds': config.get('scan_seconds', 5),
        'quiet_seconds': config.get('quiet_seconds', 30),
        'worker': _worker.status() if _worker else None,
        'last_failed': store.last_failed_job(),
    }


@app.get('/api/orders/{order_id}')
def detail(order_id: str, version: int | None = None):
    order = refresh_orders().get(order_id)
    if not order:
        raise HTTPException(404, '订单不存在')
    versions = store.versions_list(order_id)
    if version is None:
        current = batch_flow.visible(order, store.version_latest(order_id))
    else:
        current = store.version_get(order_id, version)
        if not current:
            raise HTTPException(404, '审核版本不存在')
    prior = next((v for v in versions if v['status']=='success'),None)
    active=store.active_for_screening()
    latest_current = store.version_latest(order_id)
    review, effective_latest, material = current_review(order, latest_current)
    visible=batch_flow.visible(order,current) if version is not None else current
    view=screening_view(order,visible,prior,active)
    history=bool(version is not None and (not visible or current['version_no']!=versions[0]['version_no']
                 or view['processing'] in screening.PUBLIC_STATES.values()))
    if version is not None and hasattr(app.state, 'version_source'):
        order = app.state.version_source(order, current)
    if history:
        view=screening_view(order,current,historical=True)
    missing_snapshot = app.state.standalone and version is not None and not visible
    if missing_snapshot:
        order = dict(order, image_paths={'开始': [], '结束': []})
    if version is not None and batch_flow.ROOT is not None:
        order = batch_flow.for_version(order, current) or dict(order, image_paths={'开始': [], '结束': []})
    payload = {
        'order_id': order_id, 'category': order['category'], 'elder_name': order['elder_name'],
        **({'history_state': order.get('history_state', '本机导入')} if _preview else {}),
        'batch_id': order.get('batch_id'), 'archived': bool(order.get('archived')),
        'archive_integrity_missing': bool(order.get('archive_integrity_missing')),
        'elder_age': order['elder_age'], 'elder_code': order['elder_code'],
        'elder_profile_complete': order.get('elder_profile_complete', True),
        'elder_profile_state': order.get('elder_profile_state', '已匹配'),
        'start_time': order['start_time'], 'end_time': order['end_time'],
        'address': order['address'], 'staff': order['staff'],
        'staff_is_code': order.get('staff_is_code', False),
        'images': image_payload(order_id, order, (current or {}).get('version_no')),
        'review': None if history else review,
        'has_historical_review': bool(store.review_get(order_id) and not review and not history),
        'versions': versions,
        'jobs': store.jobs_list(8, order_id),
        'latest_version_no': versions[0]['version_no'] if versions else None,
        'current_version_no': (effective_latest or {}).get('version_no'),
        'material_fingerprint': material,
        'version': current,
        'ai': (current or {}).get('result'),
        'viewing_history': history,
        'missing_snapshot': missing_snapshot,
        'screening': view,
        'service_rule': audit_core.service_rule(order['category'], receipt_sha=(current or {}).get('prompt_sha'))
                        if not current or view.get('recipe')=='R3-统一' else '',
    }
    return payload


@app.get('/api/orders/{order_id}/versions')
def versions(order_id: str):
    if order_id not in current_orders():
        raise HTTPException(404, '订单不存在')
    return store.versions_list(order_id)


@app.get('/api/orders/{order_id}/versions/{version_no}')
def version_detail(order_id: str, version_no: int):
    item = store.version_get(order_id, version_no)
    if not item:
        raise HTTPException(404, '审核版本不存在')
    return item


@app.get('/api/orders/{order_id}/images/{phase}/{index}')
def get_image(order_id: str, phase: str, index: int, version: int | None = None):
    order = refresh_orders().get(order_id)
    if version is not None and order and app.state.standalone:
        if not batch_flow.visible(order, store.version_get(order_id, version)):
            raise HTTPException(404, '当前照片与所选审次不匹配')
    if version is not None and order and hasattr(app.state, 'version_source'):
        saved = store.version_get(order_id, version)
        order = app.state.version_source(order, saved) if saved else None
    if batch_flow.ROOT is not None:
        if version is not None and order:
            saved = store.version_get(order_id, version)
            order = batch_flow.for_version(order, saved) if saved else None
        elif order and any(not p.exists() for p in order['image_paths'].get(phase, [])):
            order = refresh_orders().get(order_id)
    paths = order['image_paths'].get(phase, []) if order else []
    if index < 0 or index >= len(paths):
        raise HTTPException(404, '照片不存在')
    return FileResponse(paths[index])


# ---------- 人工复核 ----------

class ReviewInput(BaseModel):
    status: str
    note: str = ''
    version_no: int | None
    expected_latest_version_no: int | None
    material_fingerprint: str


@app.put('/api/orders/{order_id}/review')
def save_review(order_id: str, value: ReviewInput):
    orders = refresh_orders()
    order = orders.get(order_id)
    if not order:
        raise HTTPException(404, '订单不存在')
    if value.status not in ALLOWED or len(value.note) > 4000:
        raise HTTPException(400, '复核结果或备注不合法')
    try:
        fresh_material = material_key(order)
    except (OSError, ValueError) as exc:
        raise HTTPException(409, '订单材料正在变化，请刷新后重新复核') from exc
    latest = store.version_latest(order_id)
    latest_no = (latest or {}).get('version_no')
    if value.material_fingerprint != fresh_material:
        raise HTTPException(409, '人工复核期间材料已变化，请刷新后重新复核')
    effective = batch_flow.visible(order, latest)
    current_no = (effective or {}).get('version_no')
    if value.version_no != current_no:
        raise HTTPException(409, '当前审核版本已变化，请刷新后重新复核')
    saved = store.review_upsert(
        order_id, value.status, value.note, version_no=current_no,
        material_fingerprint=fresh_material,
        expected_latest_version_no=value.expected_latest_version_no,
    )
    if saved is None:
        raise HTTPException(409, '审核版本已变化，请刷新后重新复核')
    latest_after=store.version_latest(order_id)
    fresh_after=refresh_orders().get(order_id)
    if not fresh_after or material_key(fresh_after)!=fresh_material:
        raise HTTPException(409,'保存期间订单材料发生变化；该记录已留在历史中，请刷新后复核')
    effective_after=batch_flow.visible(fresh_after,latest_after)
    if (effective_after or {}).get('version_no')!=current_no:
        raise HTTPException(409,'保存期间审核版本发生变化；该记录已留在历史中，请刷新后复核')
    return {'ok': True, 'review': saved}


@app.get('/api/orders/{order_id}/review-history')
def review_history(order_id: str):
    order = refresh_orders().get(order_id)
    if not order:
        raise HTTPException(404, '订单不存在')
    _, latest, material = current_review(order, store.version_latest(order_id))
    version_no = (latest or {}).get('version_no')
    rows = store.review_history_list(order_id)
    for row in rows:
        row['is_current'] = (row['version_no'] == version_no and
                             row['material_fingerprint'] == material and
                             bool(row['material_fingerprint']))
        row['legacy_unbound'] = not row['material_fingerprint']
    return rows


@app.get('/api/export/reviews.csv')
def export_reviews():
    latest = store.latest_versions()
    success = store.latest_success_versions()
    active = store.active_for_screening()
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(['订单编号', '服务类别', '老人姓名', '当前处理进度', '结果格式', 'AI审核结论', 'AI服务证据', 'AI全程核验依据', '本次AI版本', '此前成功审次（非当前）', '人工复核结果', '人工备注', '保存时间'])
    for order_id, order in sorted(current_orders().items()):
        review, _, _ = current_review(order, latest.get(order_id))
        if not review:
            continue
        version = batch_flow.visible(order, latest.get(order_id))
        view=screening_view(order,version,success.get(order_id),active)
        values = [order_id, order['category'], order['elder_name'],
                  view['processing'], view['result_format'], view['visual_status'], view['process_status'], view['completion_status'],
                  (version or {}).get('version_no','') if view['processing'] not in screening.PUBLIC_STATES.values() else '',
                  view['prior_success_no'] or '',
                  review['status'], review['note'], review['updated_at']]
        writer.writerow(["'" + v if isinstance(v, str) and v.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')) else v
                         for v in values])
    return Response(content='\ufeff' + stream.getvalue(), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename="manual_reviews.csv"'})


# ---------- 审核任务 ----------

def enqueue(order_id: str, reason: str, *, selected=None, review_batch_id=None) -> dict:
    order = current_orders().get(order_id)
    if not order:
        raise HTTPException(404, '订单不存在')
    if not order.get('elder_profile_complete', True):
        return {'queued':False,'message':'老人档案不完整，补齐姓名和年龄后再审核'}
    if order.get('category_conflict'):
        return {'queued':False,'message':order.get('category_conflict_detail') or '订单类别与照片目录类别冲突，等待人工确认'}
    config = audit_core.load_config()
    if order.get('local_only') and reason != 'manual':
        return {'queued':False,'message':'该批仅本地导入，请单笔或勾选审核'}
    if order.get('archived') and reason != 'manual':
        return {'queued': False, 'message': '已归档订单仅可在详情页单笔重审'}
    if selected is not None and not order['photos_ready']:
        return {'queued':False,'message':'开始或结束照片不齐'}
    fp = batch_flow.fingerprint(order, config)
    if selected is not None and selected[0] != selection_token(order,fp,selected[1]):
        return {'queued':False,'message':'材料、归档位置或审核版本已变化，请刷新'}
    if batch_flow.ROOT is not None:
        previous = store.version_latest(order_id)
        if not order.get('archived') and previous and batch_flow.successful(order_id, previous['version_no'], fp):
            return {'queued': False, 'message': '本版已成功，不重复审核'}
    job_id = store.job_enqueue(order_id, fp, reason, expected_cursor=selected[1] if selected else None,
                               review_batch_id=review_batch_id,
                               material_id=material_key(order) if review_batch_id else None)
    if job_id is None and selected is not None:
        return {'queued':False,'message':'已有任务或本次选择已过期，请刷新'}
    if job_id is None:
        active = store.job_active(order_id, fp)
        return {'queued': False, 'job_id': (active or {}).get('id'), 'message': '该版本已有待处理任务'}
    return {'queued': True, 'job_id': job_id}


@app.post('/api/orders/{order_id}/audit')
def audit_one(order_id: str):
    return enqueue(order_id, 'manual')


class BatchInput(BaseModel):
    order_ids: list[str]


@app.post('/api/audit/batch')
def audit_batch(value: BatchInput):
    queued, skipped, missing = 0, 0, []
    for order_id in dict.fromkeys(value.order_ids):
        if order_id not in current_orders():
            missing.append(order_id)
            continue
        result = enqueue(order_id, 'batch')
        if result['queued']:
            queued += 1
        else:
            skipped += 1
    return {'queued': queued, 'skipped': skipped, 'missing': missing}


class SelectedReview(BaseModel):
    selection: dict[str, str]


def review_channel_ready(config):
    if offline_demo():
        return True
    mode = config.get('executor','auto')
    if not config.get('model') or not config.get('api_url') or mode not in ('auto','bridge','direct'):
        return False
    if mode == 'direct' or (mode == 'auto' and audit_core.api_reachable(config,timeout=0.5)):
        return bool(os.environ.get(config.get('api_key_env') or 'VLLM_API_KEY','').strip()
                    or Path(config.get('api_key_file') or '').is_file())
    bridge = config.get('bridge') or {}
    return bool(all(bridge.get(k) for k in ('enabled','workspace','device','remote_dir','api_key_file'))
                and all((Path(bridge['workspace'])/name).is_file() for name in ('rdterm_send.py','rdterm_pull.py')))


@app.post('/api/audit/review-selected')
def review_selected(value: SelectedReview):
    # Each checked row is an explicit single-order request. The automatic and
    # historical bulk policies are intentionally unchanged.
    ids = value.selection
    if not 1 <= len(ids) <= 200:
        raise HTTPException(422,'请勾选 1 至 200 笔订单')
    def skip_all(reason):
        return {'review_batch_id':None,'queued':0,'skipped':[{'order_id':oid,'reason':reason} for oid in ids]}
    try:
        if not review_channel_ready(audit_core.load_config()):
            return skip_all('审核通道未配置完整')
    except (OSError,ValueError,TypeError,KeyError):
        return skip_all('审核通道配置不可用')
    try:
        orders = refresh_orders()
        cursors = store.review_cursors(ids)
    except Exception:
        return skip_all('无法核对最新材料或任务，请刷新')
    skipped = []
    batch = uuid4().hex
    for oid, token in ids.items():
        if oid not in orders:
            reason = '订单不存在或已移出当前批次'
        elif not token:
            reason = '缺少选择时的材料标记，请刷新'
        else:
            try:
                result = enqueue(oid,'manual',selected=(token,cursors[oid]),review_batch_id=batch)
                if result['queued']:
                    continue
                reason = result['message']
            except (OSError,ValueError,KeyError,TypeError,HTTPException):
                reason = '材料已变化或不可读，请刷新'
            except sqlite3.Error:
                reason = '任务队列暂不可写，请先核对原任务'
        skipped.append({'order_id':oid,'reason':reason})
    count=len(ids)-len(skipped)
    return {'queued':count,'skipped':skipped,'review_batch_id':batch if count else None}


@app.get('/api/audit/review-batches')
def review_batches():
    return {'batches': store.active_review_batches()}


@app.post('/api/audit/review-batches/{review_batch_id}/stop')
def stop_selected(review_batch_id: str):
    result=store.stop_review_batch(review_batch_id)
    if result is None:
        raise HTTPException(404,'没有这个勾选重审批次')
    return result


@app.get('/api/jobs')
def jobs(limit: int = 50, order_id: str | None = None, active_only: bool = False, completed: str | None = None):
    return store.jobs_list(min(max(limit, 1), 200), order_id, active_only=active_only, completed=completed)


@app.post('/api/jobs/{job_id}/cancel')
def cancel_queued_job(job_id: int):
    item = store.job_cancel_queued(job_id)
    if not item:
        existing = store.job_get(job_id)
        if not existing:
            raise HTTPException(404, '任务不存在')
        raise HTTPException(409, '任务已开始或状态已变化，只能取消尚未开始的排队任务')
    return {'cancelled': True, 'job_id': item['id'], 'order_id': item['order_id'], 'state': item['state']}


class QueuePauseInput(BaseModel):
    paused: bool


@app.put('/api/jobs/queue-pause')
def queue_pause(value: QueuePauseInput):
    return store.queue_pause_set(value.paused)


@app.post('/api/jobs/{job_id}/resubmit')
def resubmit_held(job_id: int):
    job = store.job_get(job_id)
    if not job or job['state'] not in bridge_recovery.HELD:
        raise HTTPException(409, '原任务状态已变化，请刷新任务列表')
    try:
        record = json.loads(store.setting_get(bridge_recovery.PREFIX+str(job_id), '{}'))
        if record.get('stage') != 'operator':
            raise HTTPException(409, '原任务仍在核对中或缺少凭据')
        config = audit_core.load_config()
        order = refresh_orders().get(job['order_id'])
        if not order or not order['photos_ready'] or not review_channel_ready(config):
            raise HTTPException(409, '材料不齐或审核通道不可用')
        bridge_recovery.identity(job, record, config, RUNS, order)
        new_id = store.resubmit_parked(job, record, batch_flow.fingerprint(order, config))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, zipfile.BadZipFile, bridge_recovery.Stop):
        raise HTTPException(409, '原任务凭据或材料已变化，未派单')
    if new_id is None:
        raise HTTPException(409, '已有后续任务或审核版本，请刷新')
    return {'queued': True, 'job_id': new_id, 'order_id': job['order_id']}


class DirectRetryInput(BaseModel):
    verification_note: str = ''


@app.post('/api/jobs/{job_id}/retry-direct')
def retry_direct(job_id: int, value: DirectRetryInput):
    job = store.job_get(job_id)
    if not job:
        raise HTTPException(404,'任务不存在')
    if len(value.verification_note)>1000:
        raise HTTPException(422,'核实依据最多 1000 字')
    try:
        if not review_channel_ready(audit_core.load_config()):
            raise HTTPException(409,'审核通道不可用')
    except (OSError,ValueError,TypeError,KeyError):
        raise HTTPException(409,'审核通道配置不可用')
    if not store.direct_retry(job_id,value.verification_note):
        raise HTTPException(409,'任务状态不允许重试，或缺少可核验的未受理依据')
    return {'queued':True,'job_id':job_id,'order_id':job['order_id']}


class DirectRestoreInput(BaseModel):
    verification_note: str
    response_body: str


@app.post('/api/jobs/{job_id}/restore-direct-receipt')
def restore_direct(job_id: int, value: DirectRestoreInput):
    job=store.job_get(job_id)
    if not job:
        raise HTTPException(404,'任务不存在')
    if len(value.response_body.encode('utf-8'))>2_000_000 or len(value.verification_note)>1000:
        raise HTTPException(422,'回执最多 2 MB，核实依据最多 1000 字')
    if not restore_direct_receipt(job_id,value.response_body,value.verification_note):
        raise HTTPException(409,'无法恢复回执：任务状态已变化、回执已存在或材料版本已变化')
    return {'queued':True,'job_id':job_id,'order_id':job['order_id']}


@app.post('/api/jobs/{job_id}/close-direct-unknown')
def close_direct_unknown(job_id: int, value: DirectRetryInput):
    if len(value.verification_note)>1000:
        raise HTTPException(422,'核实依据最多 1000 字')
    if not store.direct_close_unknown(job_id,value.verification_note):
        raise HTTPException(409,'任务不能关闭；请确认没有本地回执，并填写核实依据')
    return {'closed':True,'job_id':job_id}


@app.get('/api/jobs/{job_id}')
def job(job_id: int):
    item = store.job_get(job_id)
    if not item:
        raise HTTPException(404, '任务不存在')
    return item


@app.post('/api/job-archive')
def archive_jobs():
    return {'archived': store.jobs_archive_completed()}


@app.get('/api/job-archive')
def archived_jobs(limit: int = 100):
    return {'count': store.archived_job_count(),
            'jobs': store.archived_jobs_list(min(max(limit, 1), 500))}


class AutoInput(BaseModel):
    enabled: bool


@app.get('/api/settings/auto')
def get_auto():
    return {'enabled': store.setting_get('auto_enabled', '0' if batch_flow.ROOT is not None else '1') == '1'}


@app.put('/api/settings/auto')
def set_auto(value: AutoInput):
    if offline_demo():
        raise HTTPException(409,'离线演示仅支持手动审核')
    if _preview:
        store.queue_pause_set(not value.enabled, sync_auto=True)
    else:
        store.setting_set('auto_enabled', '1' if value.enabled else '0')
    return {'enabled': value.enabled}


if __name__ == '__main__':
    import uvicorn
    if _preview:
        from audit import history_preview
        app.middleware('http')(history_preview.guard)
    try:
        uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=not _preview)
    finally:
        if _preview:
            _preview.cleanup()
