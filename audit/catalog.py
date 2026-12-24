"""订单、老人、照片目录的只读装载与增量刷新。"""
from __future__ import annotations

import csv
import os
from pathlib import Path

import openpyxl

ROOT = Path(os.environ.get('DEMO_ROOT', Path(__file__).resolve().parents[1]))
PHOTO_ROOTS = [ROOT / '服务图片', ROOT / 'inbox' / 'photos']
INBOX = ROOT / 'inbox'
EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp'}


def read_sheet(path: Path) -> list[dict]:
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = workbook.active.iter_rows(values_only=True)
        headers = [str(x).strip() if x is not None else '' for x in next(rows)]
        return [dict(zip(headers, row)) for row in rows if any(x is not None for x in row)]
    finally:
        workbook.close()


def text(value) -> str:
    return '' if value is None else str(value).strip()


def photo_files(folder: Path | None) -> list[Path]:
    if folder is None or not folder.exists():
        return []
    return sorted(p for p in folder.rglob('*') if p.is_file() and p.suffix.lower() in EXTS)


def load_elders() -> dict[str, dict]:
    path = ROOT / '老人信息.xlsx'
    if not path.exists():
        return {}
    output = {}
    for row in read_sheet(path):
        code = text(row.get('用户编码'))
        if not code:
            continue
        if code in output:
            raise ValueError('老人档案编码重复，暂停读取')
        output[code] = row
    return output


def _inbox_rows() -> list[dict]:
    path = INBOX / 'orders.csv'
    if not path.exists():
        return []
    with path.open(encoding='utf-8-sig', newline='') as f:
        return [dict(r) for r in csv.DictReader(f)]


def _photo_index() -> dict[str, tuple[str, Path]]:
    index: dict[str, tuple[str, Path]] = {}
    for root in PHOTO_ROOTS:
        if not root.exists():
            continue
        for category in root.iterdir():
            if not category.is_dir():
                continue
            for folder in category.iterdir():
                if not folder.is_dir():
                    continue
                if folder.name in index:
                    raise RuntimeError(f'照片目录订单编号重复：{folder.name}')
                index[folder.name] = (category.name, folder)
    return index


def load_orders() -> dict[str, dict]:
    """读取订单表 + 导入目录 + 照片目录，返回以订单号为键的订单字典。"""
    elders = load_elders()
    rows: list[dict] = []
    excel = ROOT / '服务订单详情.xlsx'
    if excel.exists():
        rows.extend(read_sheet(excel))
    rows.extend(_inbox_rows())

    order_rows: dict[str, dict] = {}
    for row in rows:
        order_id = text(row.get('订单号') or row.get('订单编号'))
        if not order_id:
            raise ValueError('订单表存在缺少订单编号的行，暂停读取')
        if order_id in order_rows:
            raise ValueError('订单表存在重复订单编号，暂停读取')
        order_rows[order_id] = row

    photos = _photo_index()
    orders: dict[str, dict] = {}
    for order_id, row in order_rows.items():
        category, folder = photos.get(order_id, (text(row.get('服务类别')) or '未分类', None))
        orders[order_id] = _build(order_id, row, category, folder, elders)
    # 只有照片、还没有订单行的目录也纳入，便于发现接入异常
    for order_id, (category, folder) in photos.items():
        if order_id not in orders:
            orders[order_id] = _build(order_id, {}, category, folder, elders)
    return orders


def _build(order_id: str, row: dict, category: str, folder: Path | None, elders: dict, *, images=None) -> dict:
    elder_code = text(row.get('被服务人编码'))
    elder = elders.get(elder_code, {})
    elder_complete = bool(elder_code and text(elder.get('name')) and text(elder.get('年龄')))
    if images is None:
        images = {phase: photo_files(folder / phase if folder else None) for phase in ('开始', '结束')}
    end_time = text(row.get('服务结束时间'))
    ready = bool(images['开始']) and bool(images['结束'])
    return {
        'order_id': order_id,
        'category': category,
        'elder_name': text(elder.get('name')) or '未找到老人信息',
        'elder_age': text(elder.get('年龄')),
        'elder_code': elder_code,
        'elder_profile_complete': elder_complete,
        'elder_profile_state': '已匹配' if elder_complete else '等待补档',
        'start_time': text(row.get('服务开始时间')),
        'end_time': end_time,
        'address': text(row.get('服务地址')),
        'staff': text(row.get('执行人编码')),
        'image_paths': images,
        'photos_ready': ready,
        'complete': bool(end_time and end_time != 'None') or ready,
        'folder': str(folder) if folder else '',
    }


def photo_signature(order: dict) -> list[list]:
    """照片内容指纹素材：相对路径、字节数、纳秒修改时间。"""
    signature = []
    for phase in ('开始', '结束'):
        for path in order['image_paths'][phase]:
            stat = path.stat()
            signature.append([phase, path.name, stat.st_size, stat.st_mtime_ns])
    return signature


def newest_mtime(order: dict) -> float:
    mtimes = [p.stat().st_mtime for p in order['image_paths']['开始'] + order['image_paths']['结束']]
    return max(mtimes) if mtimes else 0.0
