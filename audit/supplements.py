"""Attach only explicitly supplied missing material to the selected source rows."""
import json
import time
from functools import lru_cache

from fastapi import HTTPException

from . import batch_flow, catalog, store
from .worker import material_key


def profile_change(order, person):
    name, age = (catalog.text(person.get(k)) for k in ("name", "年龄"))
    if not name or not age:
        raise ValueError("档案缺少姓名或年龄")
    prior = order["_source_profile"] or {}
    if any(catalog.text(prior.get(k)) not in ("", value)
           for k, value in (("name", name), ("年龄", age))):
        raise ValueError("档案与现有姓名或年龄冲突")
    return not order["elder_profile_complete"]


def publish(folder, checks, people, orders, *, selected=None):
    """Plan under the scanner lock. Nothing is visible until the final rename."""
    deleted = store.deleted_order_ids()
    if selected:
        oid, material = selected
        order = orders.get(oid)
        if not order or oid in deleted or order["archived"]:
            raise HTTPException(409, "当前订单已不可补充，请刷新")
        if not material or material_key(order) != material:
            raise HTTPException(409, "订单材料已变化，请刷新详情后重试")

    changes, matched, codes = {}, set(), set()
    photos = duplicates = profiles = 0
    for oid, order in orders.items():
        code = order["elder_code"]
        if not code or code not in people or order["archived"] or oid in deleted:
            continue
        matched.add(oid)
        codes.add(code)
        try:
            if profile_change(order, people[code]):
                changes[oid] = {"profile": people[code]}
                profiles += 1
        except ValueError as exc:
            raise HTTPException(409, f"订单 {oid}：{exc}，本批未保存") from exc

    # Compare within each phase only. Keep the same image in different phases as evidence.
    known = {}
    for rel, digest in checks:
        path = folder / rel
        if "/" not in rel:
            path.unlink()  # Never retain unmatched profiles or the original spreadsheet copy.
            continue
        _, category, oid, phase, filename = rel.split("/")
        order = orders.get(oid)
        if not order or oid in deleted or order["archived"]:
            raise HTTPException(409, f"订单 {oid} 不存在、已归档或在回收站，本批未保存")
        if selected and selected[0] != oid:
            raise HTTPException(409, "照片与当前订单不符")
        if category != order["category"]:
            raise HTTPException(409, f"订单 {oid} 服务类别不一致，本批未保存")
        matched.add(oid)
        key = oid, phase
        if key not in known:
            known[key] = {p.name.casefold(): batch_flow.file_sha(p) for p in order["image_paths"][phase]}
        names = known[key]
        if filename.casefold() in names and names[filename.casefold()] != digest:
            raise HTTPException(409, f"订单 {oid} 的{phase}照片 {filename} 同名但内容不同，请核对后改名")
        if digest in names.values():
            duplicates += 1
            path.unlink()
            continue
        names[filename.casefold()] = digest
        changes.setdefault(oid, {}).setdefault("photos", {})[rel] = digest
        photos += 1
    if not matched:
        raise HTTPException(422, "未匹配到可补充的订单，请先导入订单表并核对被服务人编码")
    if changes:
        for oid, change in changes.items():
            order = orders[oid]
            change["source"] = batch_flow.digest(order["_source_row"])
            if order["elder_profile_complete"]:
                change["identity"] = batch_flow.digest([order["elder_name"], order["elder_age"]])
        manifest = json.dumps(changes, ensure_ascii=False, sort_keys=True)
        (folder / "manifest.json").write_text(manifest, encoding="utf8")
        parent = folder.parent / ".supplements"
        parent.mkdir(exist_ok=True)
        batch_flow.safe(parent)
        folder.rename(parent / f"{time.time_ns()}-{batch_flow.digest(changes)}")
    return dict(added=0, updated=len(changes), unchanged=len(matched)-len(changes),
                order_ids=sorted(matched), profiles=profiles, unmatched_profiles=len(people)-len(codes),
                photos=photos, duplicate_photos=duplicates)


@lru_cache(maxsize=2048)
def checked_digest(path, size, mtime_ns, ctime_ns):
    return batch_flow.file_sha(path)


def attach(order, change, folder, safe_parts):
    if change["source"] != batch_flow.digest(order["_source_row"]):
        raise ValueError("订单原始信息已变化")
    if "identity" in change and change["identity"] != batch_flow.digest([order["elder_name"], order["elder_age"]]):
        raise ValueError("原订单档案已变化")
    images = {phase: list(paths) for phase, paths in order["image_paths"].items()}
    person = change.get("profile")
    if person and profile_change(order, person):
        order = dict(order, elder_name=catalog.text(person["name"]), elder_age=catalog.text(person["年龄"]),
                     elder_profile_complete=True, elder_profile_state="已匹配", _source_profile=person,
                     input_row=batch_flow.digest([order["_source_row"], person]))
    for rel, digest in change.get("photos", {}).items():
        _, category, oid, phase, filename = safe_parts(rel)
        if category != order["category"] or oid != order["order_id"]:
            raise ValueError("订单与照片不匹配")
        path = batch_flow.safe(folder / rel)
        stat = path.stat()
        if checked_digest(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != digest:
            raise ValueError("补充照片已变化")
        old = next((p for p in images[phase] if p.name.casefold() == filename.casefold()), None)
        if not old:
            images[phase].append(path)
        elif batch_flow.file_sha(old) != digest:
            raise ValueError("照片重名")
    ready = all(images.values())
    return dict(order, image_paths=images, photos_ready=ready, complete=order["complete"] or ready)


def restore(root, orders, notices, safe_parts, revisions):
    parent = root / "pending" / ".supplements"
    if not parent.is_dir():
        return
    try:
        folders = sorted(batch_flow.safe(parent).iterdir())
    except (OSError, ValueError):
        notices.append(dict(batch="补充材料", reason="补充目录无法读取，请检查路径或权限"))
        return
    for folder in folders:
        if not folder.is_dir():
            continue
        try:
            manifest = batch_flow.safe(batch_flow.safe(folder) / "manifest.json")
            changes = json.loads(manifest.read_text("utf8"))
            if not isinstance(changes, dict) or folder.name.split("-", 1)[-1] != batch_flow.digest(changes):
                raise ValueError
        except (OSError, ValueError):
            notices.append(dict(batch="补充材料", reason="清单损坏或不可读，已跳过"))
            continue
        for oid, change in changes.items():
            order = orders.get(oid)
            if not order or order["archived"]:
                continue
            try:
                updated = attach(order, change, folder, safe_parts)
                revisions[oid] = (revisions[oid][0], updated["input_row"], catalog.photo_signature(updated))
                orders[oid] = updated
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                notices.append(dict(batch=oid, reason="补充材料不再匹配或文件已变动，请核对"))
                order["local_only"] = True
