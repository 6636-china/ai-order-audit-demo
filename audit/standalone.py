"""Validate one export and publish it atomically to the scanner's inbox."""

import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
import zipfile
from contextlib import closing
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from xml.etree.ElementTree import ParseError

from fastapi import HTTPException
from PIL import Image

from . import batch_flow, catalog, store
from .worker import material_key

ROOT = Path(os.environ.get("AUDIT_DATA_ROOT") or Path(__file__).resolve().parents[1] / "datas").expanduser().resolve()
MAX_BYTES = 512 * 1024 * 1024
BOOKS = {"订单信息详情.xlsx", "服务订单详情.xlsx"}
ORDER = r"[A-Za-z0-9_-]{1,80}"
PHASES = ("开始", "结束")
EXTENSIONS = catalog.EXTS
_lock = threading.RLock()
log = logging.getLogger(__name__)
_report = {}


@lru_cache(maxsize=32)
def tables(book, people, revision):
    # Cache only fields used for local display and material matching.
    elders = {}
    for row in catalog.read_sheet(people) if people else ():
        code = catalog.text(row.get("用户编码"))
        if not code:
            continue
        if code in elders:
            raise ValueError("老人编码重复")
        elders[code] = {"name": row.get("name") or row.get("姓名"), "年龄": row.get("年龄")}
    keys = ("被服务人编码", "服务类别", "服务项目编码", "服务开始时间", "服务结束时间",
            "服务地址", "执行人姓名", "执行人员姓名", "执行人编码", "当前服务状态", "终止时间")
    result = {}
    for row in catalog.read_sheet(book):
        oid = catalog.text(row.get("订单号") or row.get("订单编号"))
        if not re.fullmatch(ORDER, oid) or oid in result:
            raise ValueError("订单编号无效或重复")
        result[oid] = {key: catalog.text(row.get(key)) for key in keys}
    return result, elders


def read_batch(folder, archived=False):
    safe = batch_flow.safe
    safe(folder)
    books = [safe(folder / name) for name in BOOKS if (folder / name).is_file()]
    if not books:
        return {}, 0
    if len(books) != 1 or any(folder.glob("~$*")):
        raise ValueError("订单表重复或正在编辑")
    people = folder / "老人信息.xlsx"
    people = safe(people) if people.is_file() else None
    revision = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in (*books, people) if p)
    rows, elders = tables(books[0], people, revision)
    groups = {}
    for name in ("服务图片", "服务照片"):
        album = folder / name
        if not album.is_dir():
            continue
        for category in safe(album).iterdir():
            if not category.is_dir():
                continue
            for directory in safe(category).iterdir():
                if not directory.is_dir() or directory.name not in rows:
                    continue
                if directory.name in groups:
                    raise ValueError("照片目录重复")
                groups[directory.name] = safe(directory)
    result = {}
    for oid, row in rows.items():
        directory = groups.get(oid)
        category = row["服务类别"]
        images = {phase: [] for phase in PHASES}
        if directory:
            if category and category != directory.parent.name:
                raise ValueError("订单与照片类别冲突")
            category = directory.parent.name
            for phase in PHASES:
                stage = directory / phase
                if stage.is_dir():
                    images[phase] = sorted(safe(p) for p in safe(stage).iterdir()
                                           if p.is_file() and p.suffix.lower() in EXTENSIONS)
        order = catalog._build(oid, row, category or "未分类", directory, elders, images=images)
        staff = row["执行人姓名"] or row["执行人员姓名"]
        order.update(staff=staff or row["执行人编码"], staff_is_code=not staff and bool(row["执行人编码"]),
                     archived=archived, batch_id="standalone",
                     input_row=batch_flow.digest([row, elders.get(order["elder_code"])]),
                     local_only=bool(row["终止时间"]) or not order["end_time"])
        result[oid] = order
    return result, max(t for t, _ in revision)


def batches():
    if not ROOT.is_dir():
        return
    yield ROOT, False
    for parent in (ROOT, ROOT / "processed", ROOT / "pending"):
        if not parent.is_dir():
            continue
        for folder in sorted(batch_flow.safe(parent).iterdir()):
            if folder.name.startswith(".") or not folder.is_dir():
                continue
            if parent == ROOT and folder.name in ("processed", "pending"):
                continue
            yield folder, parent == ROOT / "processed"


def scan():
    # Select one intact export per order. Never merge photos from different batches.
    orders, ranks, notices = {}, {}, []
    with _lock:
        # Protect even failed attempts without a version and archived IDs exported again.
        with closing(store.connect()) as db:
            manual_only = {row[0] for row in db.execute("""
                SELECT order_id FROM versions WHERE status='failed'
                UNION SELECT order_id FROM jobs WHERE state='failed'
                UNION SELECT order_id FROM archived_jobs WHERE state='failed'
            """)}
        for folder, archived in batches():
            try:
                batch, revision = read_batch(folder, archived)
                if archived:
                    manual_only.update(batch)
                for oid, order in batch.items():
                    photos = catalog.photo_signature(order)
                    newest = max([revision, *(p[-1] for p in photos)])
                    rank = (not archived, newest, len(photos), order["elder_profile_complete"], str(folder))
                    if oid not in ranks or rank > ranks[oid]:
                        orders[oid], ranks[oid] = order, rank
            except Exception as exc:
                log.warning("跳过暂不可读的批次，下轮重试 (%s)", type(exc).__name__)
                notices.append(dict(batch=folder.name, reason="请检查表格、照片目录或文件占用"))
        for oid in manual_only.intersection(orders):
            orders[oid]["local_only"] = True
        _report.update(revision=batch_flow.digest([ranks, notices]), notices=notices)
    return orders


def intake_status():
    with _lock:
        return dict(_report)


def photo_ids(order):
    return {(phase, p.name) for phase, paths in order["image_paths"].items() for p in paths}


def safe_parts(name):
    parts = name.split("/")
    if any(
        not part
        or len(part) > 128
        or part.startswith(".")
        or part.endswith((" ", "."))
        or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
        or PureWindowsPath(part).is_reserved()
        for part in parts
    ):
        raise ValueError
    if len(parts) == 1 and name in BOOKS | {"老人信息.xlsx"}:
        return parts
    if (
        len(parts) == 5
        and parts[0] in ("服务图片", "服务照片")
        and re.fullmatch(ORDER, parts[2])
        and parts[3] in PHASES
        and Path(parts[4]).suffix.lower() in EXTENSIONS
    ):
        return parts
    raise ValueError


def validate(path):
    if path.suffix == ".xlsx":
        with zipfile.ZipFile(path) as archive:
            if sum(i.file_size for i in archive.infolist()) > 128 * 1024 * 1024:
                raise ValueError
    else:
        with Image.open(path, formats=["JPEG", "PNG", "BMP", "WEBP"]) as img:
            img.verify()


def publish(files, times):
    inbox = ROOT / "pending"
    inbox.mkdir(parents=True, exist_ok=True)
    try:
        batch_flow.safe(inbox)
    except ValueError as exc:
        raise HTTPException(422, "导入目录不能是链接") from exc
    folder = Path(tempfile.mkdtemp(prefix=".upload-", dir=inbox))
    try:
        if not files or (times and len(times) != len(files)):
            raise ValueError
        checks = []
        total = 0
        for i, upload in enumerate(files):
            parts = safe_parts(upload.filename or "")
            size = upload.size or 0
            total += size
            if not size or size > 32 * 1024 * 1024 or total > MAX_BYTES:
                raise HTTPException(413, "单个文件限 32 MB，每批限 512 MB")
            path = folder.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                shutil.copyfileobj(upload.file, stream)
            validate(path)
            with path.open("rb") as stream:
                checks.append((upload.filename, hashlib.file_digest(stream, "sha256").hexdigest()))
            if times and len(parts) == 5:
                stamp = int(times[i]) / 1000
                os.utime(path, (stamp, stamp))
        batch, _ = read_batch(folder)
        if not batch or sum(len(photo_ids(o)) for o in batch.values()) != sum("/" in k for k, _ in checks):
            raise HTTPException(422, "请检查订单号、照片目录，且每批只放一份订单表")
        key = hashlib.sha256(repr(sorted(checks)).encode()).hexdigest()
        target = inbox / ("web-" + key)
        with _lock:
            existing = scan()
            added = updated = 0
            if not target.exists():
                for oid, order in batch.items():
                    old = existing.get(oid)
                    if not old:
                        added += 1
                        continue
                    if material_key(old) == material_key(order):
                        continue
                    if (old["elder_profile_complete"] and not order["elder_profile_complete"]) or not (
                        photo_ids(old) <= photo_ids(order)
                    ):
                        raise HTTPException(409, f"{oid} 已有更完整的材料，请选择含原照片和老人表的完整目录")
                    updated += 1
                if added or updated:
                    folder.rename(target)
            return dict(
                added=added,
                updated=updated,
                unchanged=len(batch) - added - updated,
                photos=sum(len(photo_ids(o)) for o in batch.values()),
            )
    except HTTPException:
        raise
    except (
        ValueError,
        KeyError,
        AttributeError,
        zipfile.BadZipFile,
        FileExistsError,
        StopIteration,
        ParseError,
        TypeError,
        Image.UnidentifiedImageError,
        Image.DecompressionBombError,
        SyntaxError,
        OverflowError,
    ) as exc:
        raise HTTPException(422, "文件无效，请选择包含订单表及对应服务图片的单个批次目录") from exc
    finally:
        if folder.exists():
            shutil.rmtree(folder)
