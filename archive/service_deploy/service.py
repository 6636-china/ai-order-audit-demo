"""Private HTTP entrypoint. The original app.py remains the standalone demo."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import threading
from contextlib import closing
from pathlib import Path
from typing import Literal
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from fastapi import HTTPException, Request as WebRequest
from fastapi.responses import JSONResponse
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

DATA = Path(os.environ["AUDIT_DATA_DIR"]).resolve()
DATA.mkdir(parents=True, exist_ok=True)
TOKEN = os.environ["AUDIT_TOKEN"]
PLATFORM = os.environ["PLATFORM_URL"].rstrip("/")
if len(TOKEN) < 32 or not os.environ.get("LLM_API_KEY", "").strip():
    raise RuntimeError("Configure the internal token and model key before starting")
os.environ.update(
    DEMO_DB=str(DATA / "reviews.sqlite3"),
    DEMO_RUNS=str(DATA / "runs"),
    DEMO_CONFIG=str(DATA / "runtime.json"),
    DEMO_ROOT=str(DATA),
)
os.environ.pop("DEMO_BATCH_ROOT", None)
base = os.environ["LLM_BASE_URL"].rstrip("/")
config = dict(
    api_url=base if base.endswith("/chat/completions") else base + "/chat/completions",
    api_key_env="LLM_API_KEY",
    model=os.environ["LLM_MODEL"],
    executor="direct",
    json_mode="audit.v7",
    request_timeout=int(os.environ.get("LLM_TIMEOUT", "120")),
    quiet_seconds=0,
    scan_seconds=2,
)
(DATA / "runtime.json").write_text(json.dumps(config), encoding="utf-8")

import app as demo
import store
import batch_flow
import audit_core

api = demo.app
PREFIX = "platform:order:"
lock = threading.RLock()
PHASES = {"start": "开始", "end": "结束"}


class Photo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["start", "end"]
    photo_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    time: str
    url: str


class Material(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_no: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    category: str
    project: str
    start_time: str
    end_time: str
    profile_complete: bool
    photos: list[Photo]


@api.middleware("http")
async def internal_only(request: WebRequest, call_next):
    if request.url.path != "/health" and not hmac.compare_digest(
        request.headers.get("authorization", "").encode(), ("Bearer " + TOKEN).encode()
    ):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)


@api.get("/health")
def health():
    if not demo._worker or not demo._worker.is_alive() or demo._worker.last_error:
        raise HTTPException(503, "worker unavailable")
    return {"ok": True}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def cache_photo(oid, photo):
    path = f"/api/v1/ai-order-audit/internal/orders/{oid}/photos/{photo.photo_id}"
    if photo.url != PLATFORM + path:
        raise HTTPException(400, "invalid photo origin or order")
    folder = DATA / "evidence" / photo.sha256[:2]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (photo.photo_id + "-" + photo.sha256)
    for ext in (".jpg", ".png", ".webp", ".bmp"):
        saved = target.with_suffix(ext)
        if saved.exists() and batch_flow.file_sha(saved) == photo.sha256:
            return saved.name
    req = Request(photo.url, headers={"Authorization": "Bearer " + TOKEN})
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=20) as resp:
            data = resp.read(32 * 1024 * 1024 + 1)
        if (
            len(data) > 32 * 1024 * 1024
            or hashlib.sha256(data).hexdigest() != photo.sha256
        ):
            raise HTTPException(409, "photo changed or too large")
        with Image.open(io.BytesIO(data)) as image:
            ext = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "BMP": ".bmp"}[
                image.format
            ]
            image.verify()
    except (OSError, ValueError, KeyError, Image.DecompressionBombError) as exc:
        raise HTTPException(502, "photo unavailable or invalid") from exc
    tmp = folder / (uuid4().hex + ".part")
    tmp.write_bytes(data)
    saved = target.with_suffix(ext)
    tmp.replace(saved)
    return saved.name


def orders():
    with closing(store.connect()) as conn:
        rows = conn.execute(
            "SELECT value FROM settings WHERE key LIKE ?", (PREFIX + "%",)
        ).fetchall()
    parsed = (material_order(json.loads(row[0])) for row in rows)
    return {item["order_id"]: item for item in parsed}


def material_order(data):
    preview = data.pop("_preview", False)
    images = {"开始": [], "结束": []}
    for photo in data["photos"]:
        images[PHASES[photo["stage"]]].append(
            DATA / "evidence" / photo["sha256"][:2] / photo["file"]
        )
    return dict(
        order_id=data["order_no"],
        batch_id="platform",
        input_row=data,
        local_only=preview,
        category=data["category"],
        start_time=data["start_time"],
        end_time=data["end_time"],
        elder_profile_complete=data["profile_complete"],
        elder_name="",
        elder_age="",
        elder_code="",
        address="",
        staff="",
        image_paths=images,
        photos_ready=all(images.values()),
        complete=bool(data["end_time"]) or all(images.values()),
    )


def version_order(current, saved):
    if batch_flow.visible(current, saved):
        return current
    snapshot = store.setting_get("platform:history:" + saved["input_fingerprint"])
    if snapshot:
        old = material_order(json.loads(snapshot))
        if old["order_id"] == current["order_id"] and batch_flow.visible(old, saved):
            return old
    return dict(current, image_paths={"开始": [], "结束": []})


api.state.order_source = orders
api.state.version_source = version_order


@api.post("/internal/material", status_code=202)
def submit(value: Material, retry: bool = False, preview: bool = False):
    oid = value.order_no
    if len({p.photo_id for p in value.photos}) != len(value.photos):
        raise HTTPException(400, "duplicate photo")
    data = value.model_dump(exclude={"photos"})
    data["photos"] = [
        dict(p.model_dump(exclude={"url"}), file=cache_photo(oid, p))
        for p in sorted(value.photos, key=lambda p: (p.stage, p.time, p.photo_id))
    ]
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False)
    with lock:
        existing = store.setting_get(PREFIX + oid)
        if oid in store.deleted_order_ids():
            return {"accepted": False, "changed": False, "deleted": True}
        if preview and existing and not json.loads(existing).get("_preview"):
            return {"accepted": True, "changed": False}
        if preview:
            encoded = json.dumps(
                dict(data, _preview=True), sort_keys=True, ensure_ascii=False
            )
        same = existing == encoded
        if not same:
            fp = batch_flow.fingerprint(
                material_order(data.copy()), audit_core.load_config()
            )
            store.setting_set("platform:history:" + fp, encoded)
            store.setting_set(PREFIX + oid, encoded)
        order = demo.refresh_orders()[oid]
        fp = batch_flow.fingerprint(order, audit_core.load_config())
        # The original scanner owns first submissions, material changes and incomplete orders.
        if retry and same and order["photos_ready"] and order["elder_profile_complete"]:
            cursor = store.review_cursors([oid])[oid]
            if store.has_version(oid, fp) and not store.job_active(oid, fp):
                token = demo.selection_token(order, fp, cursor)
                return demo.enqueue(oid, "manual", selected=(token, cursor))
        return {
            "accepted": True,
            "changed": not same,
            "queued": False,
            "message": "材料已接收，等待自动检查"
            if not same
            else "已接收相同材料，未重复派单",
        }


@api.post("/internal/orders/{oid}/manual")
def manual(oid: str):
    with lock:
        order = demo.refresh_orders().get(oid)
        if not order:
            raise HTTPException(404)
        cursor = store.review_cursors([oid])[oid]
        fp = batch_flow.fingerprint(order, audit_core.load_config())
        return demo.enqueue(
            oid, "manual", selected=(demo.selection_token(order, fp, cursor), cursor)
        )


@api.get("/internal/orders/{oid}/result")
def result(oid: str, version: int | None = None):
    with lock:
        detail = demo.detail(oid, version)
        source = json.loads(store.setting_get(PREFIX + oid))
        source.pop("_preview", None)
        for photo in source["photos"]:
            photo.pop("file")
        ai = detail["ai"]
        if ai and ai.get("schema_version") != "audit.v7":
            raise HTTPException(409, "仅支持 audit.v7")
        return {
            k: detail[k]
            for k in (
                "order_id",
                "ai",
                "review",
                "versions",
                "current_version_no",
                "latest_version_no",
                "material_fingerprint",
                "viewing_history",
            )
        } | {
            "processing": detail["screening"]["processing"],
            "source_hash": batch_flow.digest(source),
            "version_no": (detail["version"] or {}).get("version_no"),
        }


@api.put("/internal/orders/{oid}/review")
def review(oid: str, value: demo.ReviewInput):
    with lock:
        detail = result(oid)
        if not detail["ai"] or detail["processing"] != "已审核":
            raise HTTPException(409, "请等待当前版本完成")
        return demo.save_review(oid, value)


@api.get("/internal/tasks")
def tasks(limit: int = 100):
    fields = ("id", "order_id", "state", "version_no", "created_at", "finished_at")
    return [
        {key: job.get(key) for key in fields}
        for job in store.jobs_list(min(max(limit, 1), 500))
    ]
