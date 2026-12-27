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
from openpyxl import load_workbook
from PIL import Image

from . import batch_flow, catalog, store, supplements
from .worker import material_key

ROOT = Path(os.environ.get("AUDIT_DATA_ROOT") or Path(__file__).resolve().parents[1] / "datas").expanduser().resolve()
MAX_BYTES = 512 * 1024 * 1024
ORDER_KEYS = ("订单号", "订单编号")
ORDER_FIELDS = ("被服务人编码", "服务类别", "服务项目编码", "服务开始时间", "服务结束时间",
                "服务地址", "执行人姓名", "执行人员姓名", "执行人编码", "当前服务状态", "终止时间")
ORDER = r"[A-Za-z0-9_-]{1,80}"
PHASES = ("开始", "结束")
EXTENSIONS = catalog.EXTS
_lock = threading.RLock()
log = logging.getLogger(__name__)
_report = {}


class ImportIssue(ValueError):
    """Safe, actionable message without any cell values."""


def read_tables(path, result, elders, sources):
    """Recognize sheets by headers, even with a cover sheet or export title."""
    # Explicitly release the file on Windows even if validation stops mid-sheet.
    with path.open("rb") as stream, closing(load_workbook(
            stream, read_only=True, data_only=True, keep_links=False)) as book:
        for sheet in book.worksheets:
            rows = enumerate(sheet.iter_rows(values_only=True), 1)
            label = f"{path.name} / {sheet.title}"
            for number, values in rows:
                if number > 10:
                    break
                header = [catalog.text(v) for v in values]
                ids = [key for key in ORDER_KEYS if key in header]
                people = "用户编码" in header and any(k in header for k in ("name", "姓名", "年龄"))
                if not ids and not people:
                    continue
                if len(ids) > 1 or (ids and people):
                    raise ImportIssue(f"{label} 第 {number} 行：表头不明确，请保留一列订单编号并将老人表分开")
                role = "订单表" if ids else "老人表"
                fields = (*ids, *ORDER_FIELDS) if ids else ("用户编码", "name", "姓名", "年龄")
                for key in fields:
                    if header.count(key) > 1:
                        raise ImportIssue(f"{label} 第 {number} 行：{key} 列重复")
                if role in sources:
                    raise ImportIssue(f"{role}重复：{sources[role]} 和 {label}，请只保留一份")
                sources[role] = label
                columns = {k: i for i, k in enumerate(header) if k in fields}
                seen = {}
                for line, cells in rows:
                    if not any(catalog.text(v) for v in cells):
                        continue
                    row = {k: cells[i] for k, i in columns.items() if i < len(cells)}
                    key = ids[0] if ids else "用户编码"
                    code = catalog.text(row.get(key))
                    if ids and not re.fullmatch(ORDER, code):
                        raise ImportIssue(f"{label} 第 {line} 行：{key} 为空或无效，仅支持 1–80 位字母、数字、下划线和短横线")
                    if not code:
                        continue
                    if code in seen:
                        raise ImportIssue(f"{label} 第 {line} 行：{key} 与第 {seen[code]} 行重复")
                    seen[code] = line
                    if ids:
                        result[code] = {k: catalog.text(row.get(k)) for k in ORDER_FIELDS}
                    else:
                        elders[code] = {"name": row.get("name") or row.get("姓名"), "年龄": row.get("年龄")}
                if ids and not seen:
                    raise ImportIssue(f"{label} 只有表头，没有订单数据")
                break


@lru_cache(maxsize=32)
def tables(books, revision, *, upload=False, profiles_only=False):
    result, elders, sources = {}, {}, {}
    for path in books:
        try:
            validate(path)
            before = len(sources)
            read_tables(path, result, elders, sources)
            if len(sources) == before and upload:
                raise ImportIssue(f"{path.name} 前 10 行未找到“订单号 / 订单编号”或老人表的“用户编码、姓名、年龄”表头")
        except ImportIssue:
            raise
        except Exception as exc:
            raise ImportIssue(f"{path.name} 无法读取，请关闭占用或重新另存为 .xlsx") from exc
    if profiles_only:
        if result or not elders:
            raise ImportIssue("补充材料只接受老人表或照片，请将含订单表的批次切换为导入订单")
        return elders
    if not result:
        raise ImportIssue("未识别订单表，请在前 10 行提供“订单号”或“订单编号”列")
    return result, elders


def read_batch(folder, archived=False, *, upload=False):
    safe = batch_flow.safe
    safe(folder)
    if any(folder.glob("~$*.xlsx")):
        raise ImportIssue("检测到临时文件，请先关闭正在编辑的表格")
    books = tuple(sorted(safe(p) for p in folder.iterdir()
                         if p.suffix.lower() == ".xlsx" and not p.name.startswith(".") and p.is_file()))
    if not books:
        return {}, 0
    revision = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in books)
    rows, elders = tables(books, revision, upload=upload)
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
                    raise ImportIssue(f"订单 {directory.name} 的照片目录重复，请保留一份")
                groups[directory.name] = safe(directory)
    result = {}
    for oid, row in rows.items():
        directory = groups.get(oid)
        category = row["服务类别"]
        images = {phase: [] for phase in PHASES}
        if directory:
            if category and category != directory.parent.name:
                raise ImportIssue(f"订单 {oid} 的照片目录与服务类别不一致")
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
                     _source_row=row, _source_profile=elders.get(order["elder_code"]),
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
        if parent != ROOT:
            yield parent, parent == ROOT / "processed"
        for folder in sorted(batch_flow.safe(parent).iterdir()):
            if folder.name.startswith(".") or not folder.is_dir():
                continue
            if parent == ROOT and folder.name in ("processed", "pending"):
                continue
            yield folder, parent == ROOT / "processed"


def scan():
    # Select one intact export, then attach only explicitly bound supplements.
    orders, ranks, notices, revisions = {}, {}, [], {}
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
                    if oid in ranks and rank <= ranks[oid]:
                        continue
                    orders[oid], ranks[oid] = order, rank
                    revisions[oid] = (rank, order["input_row"], photos)
            except Exception as exc:
                log.warning("跳过暂不可读的批次，下轮重试 (%s)", type(exc).__name__)
                reason = str(exc) if isinstance(exc, ImportIssue) else "请检查表格、照片目录或文件占用"
                notices.append(dict(batch=folder.name, reason=reason))
        supplements.restore(ROOT, orders, notices, safe_parts, revisions)
        for oid in manual_only.intersection(orders):
            orders[oid]["local_only"] = True
        _report.update(revision=batch_flow.digest([revisions, notices]), notices=notices)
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
    if len(parts) == 1 and Path(name).suffix.lower() == ".xlsx" and not name.startswith("~$"):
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
    if path.suffix.lower() == ".xlsx":
        with zipfile.ZipFile(path) as archive:
            if sum(i.file_size for i in archive.infolist()) > 128 * 1024 * 1024:
                raise ValueError
    else:
        with Image.open(path, formats=["JPEG", "PNG", "BMP", "WEBP"]) as img:
            img.verify()


def publish(files, times, *, supplement=False, selected=None, protected=()):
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
        books = sum((f.filename or "").lower().endswith(".xlsx") for f in files)
        if supplement and (books > 1 or (books and selected)):
            raise ImportIssue("补充档案时只选一份老人表，订单详情中仅可补照片")
        if not supplement and books not in (1, 2):
            raise ImportIssue("请选择一份订单表，可附一份老人表")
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
            if len(parts) == 5:
                try:
                    validate(path)
                except (ValueError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
                    raise ImportIssue(f"{upload.filename} 无法读取，请检查图片格式和文件完整性") from exc
            with path.open("rb") as stream:
                checks.append((upload.filename, hashlib.file_digest(stream, "sha256").hexdigest()))
            if times and len(parts) == 5:
                stamp = int(times[i]) / 1000
                os.utime(path, (stamp, stamp))
        if supplement:
            people = {}
            if books:
                book = next(p for p in folder.iterdir() if p.suffix.lower() == ".xlsx" and p.is_file())
                people = tables((book,), (book.stat().st_mtime_ns,), upload=True, profiles_only=True)
            with _lock:
                local = {oid: o for oid, o in scan().items() if oid not in protected}
                return supplements.publish(folder, checks, people, local, selected=selected)
        batch, _ = read_batch(folder, upload=True)
        if not batch or sum(len(photo_ids(o)) for o in batch.values()) != sum("/" in k for k, _ in checks):
            raise HTTPException(422, "请检查订单号、照片目录，且每批只放一份订单表")
        key = hashlib.sha256(repr(sorted(checks)).encode()).hexdigest()
        target = inbox / ("web-" + key)
        with _lock:
            existing = scan()
            added = updated = 0
            if not target.exists():
                for oid, order in batch.items():
                    if oid in protected:
                        continue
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
                order_ids=list(batch), added=added,
                updated=updated,
                unchanged=len(batch) - added - updated,
                photos=sum(len(photo_ids(o)) for o in batch.values()),
            )
    except ImportIssue as exc:
        raise HTTPException(422, str(exc)) from exc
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
