import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import (
    assert_project_scope,
    get_current_user,
    resolve_project_id,
    write_audit,
)
from app.database import get_db
from app.exceptions import AppError
from app.models import Device, DeviceCapability, Project, RagDocument, User
from app.seed import DEFAULT_CAPABILITY

router = APIRouter(prefix="/api", tags=["Devices & Capabilities"])


class CreateDeviceRequest(BaseModel):
    project_id: Optional[int] = None
    device_uid: str = Field(..., min_length=2, max_length=128)
    name: str = Field(..., min_length=1, max_length=128)
    chip: str = "ESP32-S3"
    board: str = "AI-PLC-S3-V2"
    firmware_version: str = "v2.1.0"
    capability_version: str = "cap-2.1.0"


class ReportCapabilityRequest(BaseModel):
    chip: str = "ESP32-S3"
    board: str = "AI-PLC-S3-V2"
    firmware_version: str = "v2.1.0"
    protocol_version: str = "ble-ota-1.0"
    capability_version: str = "cap-2.1.0"
    api_version: str = "1.0"
    channel_groups: List[Dict[str, Any]] = Field(default_factory=lambda: DEFAULT_CAPABILITY["channel_groups"])
    pwm_channels: List[str] = Field(default_factory=lambda: DEFAULT_CAPABILITY["pwm_channels"])
    relay_channels: List[str] = Field(default_factory=lambda: DEFAULT_CAPABILITY["relay_channels"])
    storage_kb: int = 4096
    ble: Dict[str, Any] = Field(default_factory=lambda: DEFAULT_CAPABILITY["ble"])
    micropython_runtime: Dict[str, Any] = Field(default_factory=lambda: DEFAULT_CAPABILITY["micropython_runtime"])
    resource_limits: Dict[str, Any] = Field(default_factory=lambda: DEFAULT_CAPABILITY["resource_limits"])


def serialize_device(d: Device) -> dict:
    return {
        "id": d.id,
        "project_id": d.project_id,
        "device_uid": d.device_uid,
        "name": d.name,
        "chip": d.chip,
        "board": d.board,
        "firmware_version": d.firmware_version,
        "capability_version": d.capability_version,
        "last_online": d.last_online.isoformat() if d.last_online else None,
    }


@router.get("/devices")
def list_devices(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    rows = db.query(Device).filter(Device.project_id == pid).order_by(Device.id.asc()).all()
    return {"items": [serialize_device(d) for d in rows]}


@router.post("/devices")
def create_device(
    body: CreateDeviceRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)
    proj = db.query(Project).filter(Project.id == pid).first()
    if user.role != "B" and (not proj or proj.owner_id != user.id):
        write_audit(db, request, user, "device_create_denied", "project", str(pid), {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：仅管理员 (B) 或项目所有者可注册设备")

    if db.query(Device).filter(Device.device_uid == body.device_uid).first():
        raise AppError(409, "DEVICE_EXISTS", f"设备 {body.device_uid} 已存在")
    data = body.model_dump()
    data["project_id"] = pid
    d = Device(**data)
    db.add(d)
    db.commit()
    db.refresh(d)
    write_audit(db, request, user, "device_create", "device", str(d.id), {"device_uid": d.device_uid, "project_id": pid}, 200)
    return serialize_device(d)


@router.get("/devices/{device_id}")
def get_device(
    device_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    d = db.query(Device).filter(Device.id == device_id).first()
    if not d:
        raise AppError(404, "DEVICE_NOT_FOUND", "设备不存在")
    assert_project_scope(db, user, d.project_id, pid)
    return serialize_device(d)


@router.post("/devices/{device_id}/capabilities")
def report_capabilities(
    device_id: int,
    body: ReportCapabilityRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request)
    d = db.query(Device).filter(Device.id == device_id).first()
    if not d:
        raise AppError(404, "DEVICE_NOT_FOUND", "设备不存在")
    assert_project_scope(db, user, d.project_id, pid)

    # RBAC: Prevent Contributor A from forging hardware pin whitelist capabilities
    proj = db.query(Project).filter(Project.id == d.project_id).first()
    if user.role != "B" and (not proj or proj.owner_id != user.id):
        write_audit(db, request, user, "device_capability_report_denied", "device", str(d.id), {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：仅管理员 (B) 或项目所有者可上报设备硬件能力快照")

    payload = body.model_dump()
    conflicts = []
    cloud_docs = (
        db.query(RagDocument)
        .filter(
            RagDocument.project_id == d.project_id,
            RagDocument.scope == "public",
            RagDocument.board == body.board,
        )
        .all()
    )
    for doc in cloud_docs:
        if doc.firmware and doc.firmware != body.firmware_version:
            conflicts.append(
                {
                    "doc_id": doc.id,
                    "doc_title": doc.title,
                    "cloud_firmware": doc.firmware,
                    "device_firmware": body.firmware_version,
                    "resolution": "以固件上报能力为准，已记录差异，未静默覆盖云端文档",
                }
            )

    cap = DeviceCapability(
        device_id=d.id,
        capability_version=body.capability_version,
        firmware_version=body.firmware_version,
        payload_json=json.dumps(payload, ensure_ascii=False),
        conflicts_json=json.dumps(conflicts, ensure_ascii=False),
        reported_by=user.id,
    )
    db.add(cap)
    d.chip = body.chip
    d.board = body.board
    d.firmware_version = body.firmware_version
    d.capability_version = body.capability_version
    d.last_online = datetime.now(timezone.utc)
    db.commit()
    db.refresh(cap)

    write_audit(
        db,
        request,
        user,
        "device_capability_report",
        "device",
        str(d.id),
        {"capability_version": body.capability_version, "conflicts_count": len(conflicts)},
        200,
    )
    return {
        "device_id": d.id,
        "capability_version": cap.capability_version,
        "firmware_version": cap.firmware_version,
        "capabilities": payload,
        "conflicts": conflicts,
        "reported_at": cap.created_at.isoformat() if cap.created_at else None,
    }


@router.get("/devices/{device_id}/capabilities")
def get_capabilities(
    device_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    d = db.query(Device).filter(Device.id == device_id).first()
    if not d:
        raise AppError(404, "DEVICE_NOT_FOUND", "设备不存在")
    assert_project_scope(db, user, d.project_id, pid)

    cap = (
        db.query(DeviceCapability)
        .filter(DeviceCapability.device_id == d.id)
        .order_by(DeviceCapability.id.desc())
        .first()
    )
    if not cap:
        raise AppError(404, "CAPABILITY_NOT_FOUND", "该设备尚未上报能力快照")
    return {
        "device_id": d.id,
        "device_uid": d.device_uid,
        "capability_version": cap.capability_version,
        "firmware_version": cap.firmware_version,
        "capabilities": json.loads(cap.payload_json),
        "conflicts": json.loads(cap.conflicts_json or "[]"),
        "reported_at": cap.created_at.isoformat() if cap.created_at else None,
    }
