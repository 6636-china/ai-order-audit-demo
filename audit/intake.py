"""Pending-package shape recognition and a private, minimal local people directory."""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
import openpyxl
from PIL import Image

from . import catalog, store

WAIT = 'Excel 正在保存或文件仍在复制，等待重试'
STAGES = ('开始', '结束')
OID = ('订单号', '订单编号')
PERSON = ('用户编码', 'name', '年龄')


class Problem(ValueError):
    """Only these curated, non-record explanations are safe for the local UI."""


def owner_lock(path):
    return path.name.startswith('~$') and path.suffix.lower() == '.xlsx'


def locked(folder):
    return any(owner_lock(p) for p in folder.iterdir())


def layout(folder, safe):
    sheets, roots = [], []
    for path in sorted(safe(folder).iterdir()):
        if owner_lock(path):
            continue  # do not stat, open, hash or move Excel owner files
        safe(path)
        if path.is_dir() and not path.name.startswith('.'):
            roots.append(path)
        elif path.suffix.lower() == '.xlsx' and path.is_file() and path.stat().st_nlink == 1:
            sheets.append(path)
        else:
            raise Problem('批次包含未识别文件，等待复制完成或核对目录')
    if not sheets:
        raise Problem('缺少订单表（.xlsx）')
    if len(roots) != 1:
        raise Problem('照片目录不唯一' if roots else '缺少照片目录')
    return sheets, roots[0]


def role(headers):
    ids = [h for h in headers if h in OID]
    if len(ids) > 1:
        raise Problem('订单号或订单编号列重复，请只保留一列')
    for h in PERSON + ('被服务人编码',):
        if headers.count(h) > 1:
            raise Problem('关键表头重复：'+h)
    if ids and '用户编码' in headers:
        raise Problem('同一表头同时匹配订单与人员，请分表提供')
    if ids and '被服务人编码' in headers:
        return 'orders', ids[0]
    if set(PERSON).issubset(headers):
        return 'people', ''
    if ids:
        raise Problem('订单表缺少被服务人编码')
    if '用户编码' in headers:
        raise Problem('人员表须有用户编码、name、年龄列')
    return None


def read_book(path):
    try:
        # Keep the original value types and header spelling: existing receipt hashes depend on them.
        with path.open('rb') as handle, closing(openpyxl.load_workbook(
                handle, read_only=True, data_only=True, keep_links=False)) as book:
            found = []
            for sheet in book.worksheets:
                rows = sheet.iter_rows(values_only=True)
                header = [catalog.text(x) for x in next(rows, ())]
                kind = role(header)
                if kind:
                    found.append((*kind, [dict(zip(header, row)) for row in rows
                                           if any(x is not None for x in row)]))
            if not found:
                raise Problem('无法识别表头：订单号或订单编号、被服务人编码；人员表需用户编码、name、年龄')
            if len(found) > 1:
                raise Problem('工作簿包含多个可用工作表，无法唯一识别')
            return found[0]
    except Problem:
        raise
    except Exception as exc:
        raise Problem(WAIT+'；持续失败请检查工作簿格式') from exc


def tables(paths):
    by_role = {}
    for path in paths:
        kind, field, rows = read_book(path)
        if kind in by_role:
            raise Problem(('订单表' if kind == 'orders' else '人员表')+'重复，请只留一份')
        by_role[kind] = path, field, rows
    if 'orders' not in by_role:
        raise Problem('缺少订单表')
    return by_role['orders'], by_role.get('people')


def index_people(rows):
    by_code = {}
    for row in rows:
        code = catalog.text(row.get('用户编码'))
        if not code or code in by_code:
            raise Problem('人员表的用户编码缺失或重复')
        small(row)
        by_code[code] = row
    if not by_code:
        raise Problem('人员表为空')
    return by_code


def small(row):
    name, age = catalog.text(row.get('name')), catalog.text(row.get('年龄'))
    if not name:
        raise Problem('姓名缺失，等待补档')
    if not age:
        raise Problem('年龄缺失，等待补档')
    return name, age


def master():
    path = store.DB.with_name('elders.sqlite3')
    if path.resolve()!=path or (os.path.lexists(path) and (
            path.is_symlink() or not path.is_file() or path.stat().st_nlink!=1)):
        raise Problem('本地人员库路径异常')
    return path


def seed_profiles():
    # Explicit, operator-only initialization from the one owner-approved historical workbook.
    # No automatic learning from pending, TEST or arbitrary sources. Not a web endpoint.
    from . import batch_flow as flow
    _,processed = flow.roots()
    batch = os.environ.get('DEMO_ELDER_SEED_BATCH','').strip()
    if not flow.valid_id(batch) or batch.upper().startswith('TEST'):
        raise Problem('请配置已确认的正式历史批次，不能从测试批次建立总库')
    source = flow.safe(flow.safe(processed/batch)/'老人信息.xlsx')
    if source.stat().st_nlink != 1 or locked(source.parent):
        raise Problem('正式来源不可用或正在编辑')
    before = flow.file_sha(source)
    kind, _, rows = read_book(source)
    if kind!='people' or before!=flow.file_sha(source) or locked(source.parent):
        raise Problem('正式来源已变化，请先核对')
    donor = {code:small(row) for code,row in index_people(rows).items()}
    if any(code.upper().startswith('TEST') for code in donor):
        raise Problem('正式来源含测试编码，未导入')
    with closing(sqlite3.connect(master())) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS elders(code TEXT PRIMARY KEY, name TEXT NOT NULL, age TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS frozen(batch TEXT, code TEXT, name TEXT NOT NULL, age TEXT NOT NULL, PRIMARY KEY(batch,code))')
        count = db.total_changes
        merge(db, donor)
        return {'total':db.execute('SELECT COUNT(*) FROM elders').fetchone()[0],
                'inserted':db.total_changes-count}


def merge(db, values, snapshot=None):
    if snapshot is None:
        query='SELECT name,age FROM elders WHERE code=?'
        statement='INSERT INTO elders VALUES(?,?,?)'
    else:
        query='SELECT name,age FROM frozen WHERE batch=? AND code=?'
        statement='INSERT INTO frozen VALUES(?,?,?,?)'
    for code, pair in values.items():
        key = (code,) if snapshot is None else (snapshot,code)
        saved = db.execute(query,key).fetchone()
        if saved is not None and saved != pair:
            raise Problem('同编码姓名或年龄冲突，未覆盖本地存档')
        if saved is None:
            db.execute(statement,(*key,*pair))


def resolve(codes, supplied=None, *, snapshot=None):
    if supplied is not None and not codes.issubset(supplied):
        raise Problem('订单关联的用户编码不在随批人员表中，请补档')
    if supplied is not None:
        for code in codes:
            small(supplied[code])
    path=master()
    if not path.exists():
        if supplied is not None:
            return supplied
        raise Problem('人员总库尚未建立，等待补档')
    found = {}
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
            db.execute('BEGIN')
            for code in codes:
                pair = (db.execute('SELECT name, age FROM elders WHERE code=?',(code,)) if snapshot is None
                        else db.execute('SELECT name, age FROM frozen WHERE batch=? AND code=?',(snapshot,code))).fetchone()
                if not pair:
                    raise Problem('本地人员库未匹配该批部分用户编码，等待补档')
                if not catalog.text(pair[0]) or not catalog.text(pair[1]):
                    raise Problem('本地人员档案姓名或年龄缺失，等待补档')
                if supplied is not None and small(supplied[code]) != pair:
                    raise Problem('随批人员与本地档案同码但姓名或年龄冲突，等待核对')
                found[code]={'用户编码':code,'name':pair[0],'年龄':pair[1]}
    except sqlite3.Error as exc:
        raise Problem('本地人员库暂不可读，等待重试') from exc
    return supplied if supplied is not None else found


def freeze(orders,snapshot):
    rows = {o['elder_code']:(o['elder_name'],o['elder_age']) for o in orders.values()}
    with closing(sqlite3.connect(master().as_uri()+'?mode=rw',uri=True)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        merge(db,rows,snapshot)


def usable_image(path):
    try:
        with Image.open(path) as image:
            image.load()
    except Exception as exc:
        raise Problem('照片未完整复制或已损坏，等待重试') from exc
