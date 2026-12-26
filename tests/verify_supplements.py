"""Synthetic supplement safety checks. No production source or model access."""
import io
import os
import sys
from pathlib import Path

from fastapi import HTTPException
from openpyxl import Workbook
from PIL import Image
from starlette.datastructures import UploadFile

from test_support import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def sheet(*rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    return buf.getvalue()


def image(color):
    buf = io.BytesIO()
    Image.new("RGB", (15, 15), color).save(buf, format="PNG")
    return buf.getvalue()


def add(files, *, selected=None, error=None):
    uploads = [UploadFile(io.BytesIO(data), filename=name, size=len(data)) for name, data in files.items()]
    try:
        result = standalone.publish(uploads, [], supplement=True, selected=selected)
    except HTTPException as exc:
        assert exc.status_code == error, exc.detail
    else:
        assert not error, "expected the whole batch to fail"
        return result


with TemporaryDirectory() as tmp:
    root = Path(tmp)
    data = root / "datas"
    orders = data / "pending" / "original"
    orders.mkdir(parents=True)
    os.environ.update(AUDIT_DATA_ROOT=str(data), DEMO_DB=str(root / "test.sqlite3"),
                      DEMO_RUNS=str(root / "runs"), DEMO_CONFIG=str(root / "none"))
    import app
    from audit import standalone, store, supplements, batch_flow, audit_core
    app.app.state.standalone = True
    from audit.worker import material_key

    store.init()
    store.queue_pause_set(True)
    header = ["订单编号", "服务类别", "被服务人编码", "服务地址"]
    source = orders / "订单.xlsx"
    raw = sheet(header, ["S1", "助洁", "001", "合成甲"], ["S2", "助洁", "001", "合成乙"])
    source.write_bytes(raw)
    profile = ["用户编码", "姓名", "年龄"]
    people = {"档案.xlsx": sheet(profile, ["001", "样本", 70], ["002", "无关", 80])}
    start, end = "服务图片/助洁/S1/开始/a.png", "服务图片/助洁/S1/结束/b.png"
    before = standalone.scan()
    token = material_key(before["S1"])
    add({**people, start: image("red"), end.replace("S1", "BAD"): image("blue")}, error=409)
    assert not (orders.parent / ".supplements").exists()
    assert add(people)["profiles"] == 2
    assert add(people)["updated"] == 0
    add({start: image("red")}, selected=("S1", token), error=409)
    add({"档案.xlsx": sheet(profile, ["001", "另一人", 70])}, error=409)
    add({"档案.xlsx": sheet(profile, ["999", "不存在", 60])}, error=422)
    add({start.replace("助洁", "助餐"): image("red")}, error=409)
    assert add({start: image("red")})["photos"] == 1
    fp = batch_flow.fingerprint(standalone.scan()["S1"], audit_core.load_config())
    version = store.version_add("S1", source="manual", status="failed", fingerprint=fp)
    assert app.detail("S1", version)["images"]["开始"][0]["url"].endswith(f"?version={version}")
    assert add({start.replace("a.png", "copy.png"): image("red")})["duplicate_photos"] == 1
    add({end: image("blue"), start: image("green")}, error=409)
    assert not standalone.scan()["S1"]["photos_ready"]
    assert add({end: image("blue")})["photos"] == 1
    store.soft_delete_order("S2")
    add({start.replace("S1", "S2"): image("red")}, error=409)

    standalone.tables.cache_clear()
    supplements.checked_digest.cache_clear()
    after = standalone.scan()
    assert after["S1"]["photos_ready"] and not after["S2"]["photos_ready"]
    historical = app.detail("S1", version)
    assert historical["missing_snapshot"] and not any(historical["images"].values())
    assert historical["version"]["status"] == "failed"
    try:
        app.get_image("S1", "结束", 0, version)
    except HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("new photo shown as historical evidence")
    assert after["S1"]["elder_name"] == after["S2"]["elder_name"] == "样本"
    assert material_key(after["S1"]) != token
    assert source.read_bytes() == raw and not list(orders.parent.glob(".upload-*"))
    saved = orders.parent / ".supplements"
    assert not list(saved.rglob("*.xlsx"))
    assert all("无关" not in f.read_text("utf8") for f in saved.glob("*/manifest.json"))

    source.write_bytes(sheet(header, ["S1", "助洁", "003", "合成丙"]))
    changed = standalone.scan()["S1"]
    assert not changed["elder_profile_complete"] and not any(changed["image_paths"].values())
    assert standalone.intake_status()["notices"]
    assert not store.jobs_list()
    print("PASS profile matching, incremental photos, atomic conflicts, duplicates, stale versions and recovery")
