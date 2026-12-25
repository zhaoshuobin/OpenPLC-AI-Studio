import hashlib
import json
import uuid
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app import config
from app.auth import (
    assert_project_scope,
    get_current_user,
    resolve_project_id,
    write_audit,
)
from app.database import get_db
from app.exceptions import AppError, redact_sensitive
from app.models import (
    CodeArtifact,
    Device,
    DownloadEvent,
    DownloadTask,
    FlowchartVersion,
    ReleasePackage,
    RunLog,
    RuntimeAction,
    User,
)

router = APIRouter(prefix="/api", tags=["Releases, Download Tasks & Device Simulator"])

VALID_EVENT_TYPES = {
    "CLIENT_FETCHED",
    "BEGIN",
    "DATA",
    "ACK",
    "RESUME",
    "END",
    "COMMIT",
    "FAILED",
    "ABORT",
}


class CreateReleaseRequest(BaseModel):
    project_id: Optional[int] = None
    code_artifact_id: int


class CreateDownloadTaskRequest(BaseModel):
    project_id: Optional[int] = None
    release_id: int
    device_id: int = 1


class ReportDownloadEventRequest(BaseModel):
    event_key: Optional[str] = None
    event_type: str
    seq: int = 0
    offset: int = 0
    chunk_size: int = 0
    crc32: Optional[str] = None
    sha256: Optional[str] = None
    detail: Optional[Dict[str, Any]] = None


class SimulateDeviceRequest(BaseModel):
    project_id: Optional[int] = None
    release_id: int
    device_id: int = 1
    simulate_interrupt: bool = False
    chunk_size: int = 200


class RunLogItem(BaseModel):
    level: str = "INFO"
    message: str


class BatchRunLogsRequest(BaseModel):
    project_id: Optional[int] = None
    device_id: int = 1
    logs: List[RunLogItem]


class RuntimeActionRequest(BaseModel):
    project_id: Optional[int] = None
    device_id: int = 1
    action: str  # start | stop | repl | status
    payload: str = ""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _crc32_hex(data: bytes) -> str:
    return f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"


@router.post("/releases")
def create_release(
    body: CreateReleaseRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)
    art = db.query(CodeArtifact).filter(CodeArtifact.id == body.code_artifact_id).first()
    if not art:
        raise AppError(404, "ARTIFACT_NOT_FOUND", "代码产物不存在")
    assert_project_scope(db, user, art.project_id, pid)
    if user.role != "B" and art.created_by != user.id:
        raise AppError(403, "FORBIDDEN", "无权为其他用户的代码产物创建发布包")

    if art.review_status != "approved":
        write_audit(
            db,
            request,
            user,
            "release_blocked_unapproved",
            "code_artifact",
            str(art.id),
            {"review_status": art.review_status},
            409,
        )
        raise AppError(
            409,
            "CODE_NOT_APPROVED",
            f"门禁拦截 (409)：代码产物 #{art.id} 当前状态为 `{art.review_status}`，必须经管理员审查批准后才允许创建发布包",
            details={"artifact_id": art.id, "review_status": art.review_status},
        )

    device = db.query(Device).filter(Device.id == art.device_id).first()
    if not device:
        raise AppError(404, "DEVICE_NOT_FOUND", "关联设备不存在")
    if device.capability_version != art.capability_version:
        raise AppError(
            409,
            "CAPABILITY_VERSION_MISMATCH",
            f"设备当前能力版本 ({device.capability_version}) 与代码产物 ({art.capability_version}) 不匹配",
        )

    # IMMUTABLE SNAPSHOT: Always read frozen FlowchartVersion matching art.flow_version + art.snapshot_hash!
    frozen_ver = (
        db.query(FlowchartVersion)
        .filter(
            FlowchartVersion.flow_id == art.flow_id,
            FlowchartVersion.version == art.flow_version,
            FlowchartVersion.snapshot_hash == art.snapshot_hash,
            FlowchartVersion.status == "confirmed",
        )
        .order_by(FlowchartVersion.id.desc())
        .first()
    )
    if not frozen_ver:
        raise AppError(
            409,
            "SNAPSHOT_NOT_FOUND",
            "找不到与代码产物匹配的不可变已确认流程图快照，拒绝打包",
        )

    release_uid = f"rel-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    flow_json_str = json.dumps(
        {
            "flow_id": art.flow_id,
            "version": frozen_ver.version,
            "snapshot_hash": frozen_ver.snapshot_hash,
            "nodes": json.loads(frozen_ver.nodes_json),
            "edges": json.loads(frozen_ver.edges_json),
        },
        ensure_ascii=False,
        indent=2,
    )

    files_map = {
        "main.py": art.main_py.encode("utf-8"),
        "config.json": art.config_json.encode("utf-8"),
        "flow.json": flow_json_str.encode("utf-8"),
        "flow.mermaid": frozen_ver.mermaid_text.encode("utf-8"),
        "io_binding.json": art.io_binding_json.encode("utf-8"),
    }

    file_entries = [
        {"name": fname, "size": len(fbytes), "sha256": _sha256_bytes(fbytes)}
        for fname, fbytes in files_map.items()
    ]

    manifest = {
        "release_id": release_uid,
        "flow_id": art.flow_id,
        "flow_version": frozen_ver.version,
        "snapshot_hash": frozen_ver.snapshot_hash,
        "api_version": "1.0",
        "capability_version": art.capability_version,
        "created_by": user.username,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": file_entries,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    config.ensure_data_dirs(config.DATA_DIR)
    zip_path = config.RELEASES_DIR / f"{release_uid}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fname, fbytes in files_map.items():
            zf.writestr(fname, fbytes)
        zf.writestr("manifest.json", manifest_bytes)

    pkg_bytes = zip_path.read_bytes()
    manifest["package_size"] = len(pkg_bytes)
    manifest["package_sha256"] = _sha256_bytes(pkg_bytes)

    rel = ReleasePackage(
        release_id=release_uid,
        project_id=art.project_id,
        code_artifact_id=art.id,
        flow_id=art.flow_id,
        flow_version=frozen_ver.version,
        snapshot_hash=frozen_ver.snapshot_hash,
        device_id=device.id,
        capability_version=art.capability_version,
        api_version="1.0",
        manifest_json=json.dumps(manifest, ensure_ascii=False),
        zip_path=str(zip_path),
        created_by=user.id,
    )
    db.add(rel)
    db.commit()
    db.refresh(rel)

    write_audit(db, request, user, "release_create", "release", str(rel.id), {"release_id": release_uid, "project_id": art.project_id}, 200)
    return {
        "id": rel.id,
        "project_id": rel.project_id,
        "release_id": rel.release_id,
        "device_id": rel.device_id,
        "capability_version": rel.capability_version,
        "manifest": manifest,
    }


def _can_access_release(db: Session, user: User, rel: ReleasePackage) -> bool:
    """Admin B sees all project releases; Role A sees own releases AND releases built from own CodeArtifact."""
    if user.role == "B" or rel.created_by == user.id:
        return True
    art = db.query(CodeArtifact).filter(CodeArtifact.id == rel.code_artifact_id).first()
    return bool(art and art.created_by == user.id)


@router.get("/releases")
def list_releases(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(ReleasePackage).filter(ReleasePackage.project_id == pid)
    if user.role != "B":
        owned_art_ids = [
            r[0]
            for r in db.query(CodeArtifact.id)
            .filter(CodeArtifact.project_id == pid, CodeArtifact.created_by == user.id)
            .all()
        ]
        if owned_art_ids:
            q = q.filter(
                or_(
                    ReleasePackage.created_by == user.id,
                    ReleasePackage.code_artifact_id.in_(owned_art_ids),
                )
            )
        else:
            q = q.filter(ReleasePackage.created_by == user.id)
    rows = q.order_by(ReleasePackage.id.desc()).all()
    return {
        "items": [
            {
                "id": r.id,
                "project_id": r.project_id,
                "release_id": r.release_id,
                "code_artifact_id": r.code_artifact_id,
                "flow_id": r.flow_id,
                "flow_version": r.flow_version,
                "snapshot_hash": r.snapshot_hash,
                "device_id": r.device_id,
                "capability_version": r.capability_version,
                "manifest": json.loads(r.manifest_json),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


@router.get("/releases/{rel_id}/package")
def download_release_package(
    rel_id: int,
    request: Request,
    task_id: Optional[int] = None,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    rel = db.query(ReleasePackage).filter(ReleasePackage.id == rel_id).first()
    if not rel:
        raise AppError(404, "RELEASE_NOT_FOUND", "发布包不存在")
    assert_project_scope(db, user, rel.project_id, pid)
    if not _can_access_release(db, user, rel):
        raise AppError(403, "FORBIDDEN", "无权拉取其他用户的发布包")

    p = Path(rel.zip_path)
    if not p.exists():
        raise AppError(404, "PACKAGE_FILE_MISSING", "发布包文件缺失")

    if task_id is not None:
        task_q = db.query(DownloadTask).filter(
            DownloadTask.id == task_id,
            DownloadTask.release_id == rel.id,
            DownloadTask.project_id == rel.project_id,
        )
        if user.role != "B":
            task_q = task_q.filter(DownloadTask.created_by == user.id)
        task = task_q.first()
        if task and task.status in ("CREATED", "PACKAGE_READY"):
            _apply_download_event(
                db=db,
                task=task,
                event_type="CLIENT_FETCHED",
                seq=0,
                offset=0,
                chunk_size=0,
                crc32=None,
                sha256=None,
                event_key=f"HTTP_FETCH:{task.id}",
                detail={"note": "HTTP package fetched (not device committed)"},
            )

    write_audit(db, request, user, "release_package_fetch", "release", str(rel.id), {"release_id": rel.release_id}, 200)
    return FileResponse(str(p), media_type="application/zip", filename=f"{rel.release_id}.zip")


def serialize_task(t: DownloadTask, events: Optional[List[DownloadEvent]] = None) -> dict:
    data = {
        "id": t.id,
        "project_id": t.project_id,
        "release_id": t.release_id,
        "device_id": t.device_id,
        "status": t.status,
        "attempt_id": t.attempt_id,
        "total_bytes": t.total_bytes,
        "confirmed_offset": t.confirmed_offset,
        "last_seq": t.last_seq,
        "expected_sha256": t.expected_sha256,
        "committed_at": t.committed_at.isoformat() if t.committed_at else None,
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }
    if events is not None:
        data["events"] = [
            {
                "id": e.id,
                "attempt_id": e.attempt_id,
                "event_key": e.event_key,
                "event_type": e.event_type,
                "seq": e.seq,
                "offset": e.offset,
                "chunk_size": e.chunk_size,
                "crc32": e.crc32,
                "payload": json.loads(e.payload_json or "{}"),
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events
        ]
    return data


@router.post("/download-tasks")
def create_download_task(
    body: CreateDownloadTaskRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)
    rel = db.query(ReleasePackage).filter(ReleasePackage.id == body.release_id).first()
    if not rel:
        raise AppError(404, "RELEASE_NOT_FOUND", "发布包不存在")
    assert_project_scope(db, user, rel.project_id, pid)
    if not _can_access_release(db, user, rel):
        raise AppError(403, "FORBIDDEN", "无权为其他用户的发布包创建下发任务")

    device = db.query(Device).filter(Device.id == body.device_id).first()
    if not device:
        raise AppError(404, "DEVICE_NOT_FOUND", "目标设备不存在")
    assert_project_scope(db, user, device.project_id, rel.project_id)
    if device.capability_version != rel.capability_version:
        raise AppError(409, "CAPABILITY_VERSION_MISMATCH", "设备能力版本与发布包不匹配，拒绝下发")

    manifest = json.loads(rel.manifest_json)
    task = DownloadTask(
        project_id=rel.project_id,
        release_id=rel.id,
        device_id=device.id,
        status="PACKAGE_READY",
        attempt_id=0,
        total_bytes=int(manifest.get("package_size", 0)),
        confirmed_offset=0,
        last_seq=0,
        expected_sha256=manifest.get("package_sha256", ""),
        created_by=user.id,
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    write_audit(db, request, user, "download_task_create", "download_task", str(task.id), {"release_id": rel.id}, 200)
    return serialize_task(task, [])


@router.get("/download-tasks")
def list_download_tasks(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(DownloadTask).filter(DownloadTask.project_id == pid)
    if user.role != "B":
        q = q.filter(DownloadTask.created_by == user.id)
    rows = q.order_by(DownloadTask.id.desc()).all()
    return {"items": [serialize_task(r) for r in rows]}


@router.get("/download-tasks/{task_id}")
def get_download_task(
    task_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    task = db.query(DownloadTask).filter(DownloadTask.id == task_id).first()
    if not task:
        raise AppError(404, "TASK_NOT_FOUND", "下载任务不存在")
    assert_project_scope(db, user, task.project_id, pid)
    if user.role != "B" and task.created_by != user.id:
        raise AppError(403, "FORBIDDEN", "无权查看其他用户的下载任务")

    events = (
        db.query(DownloadEvent)
        .filter(DownloadEvent.task_id == task.id)
        .order_by(DownloadEvent.id.asc())
        .all()
    )
    return serialize_task(task, events)


def _load_release_bytes(db: Session, release_id: int) -> bytes:
    rel = db.query(ReleasePackage).filter(ReleasePackage.id == release_id).first()
    if not rel:
        return b""
    p = Path(rel.zip_path)
    return p.read_bytes() if p.exists() else b""


def _apply_download_event(
    db: Session,
    task: DownloadTask,
    event_type: str,
    seq: int,
    offset: int,
    chunk_size: int,
    crc32: Optional[str],
    sha256: Optional[str],
    event_key: Optional[str],
    detail: Optional[dict],
) -> tuple[bool, DownloadEvent]:
    etype = (event_type or "").upper().strip()
    if etype not in VALID_EVENT_TYPES:
        raise AppError(400, "INVALID_EVENT_TYPE", f"不支持的下载事件类型: {etype}")

    if etype == "BEGIN" and not event_key:
        key = f"BEGIN:a{task.attempt_id + 1}:0:0"
    else:
        key = event_key or f"{etype}:a{task.attempt_id}:{seq}:{offset}"
    existing = (
        db.query(DownloadEvent)
        .filter(DownloadEvent.task_id == task.id, DownloadEvent.event_key == key)
        .first()
    )
    if existing:
        return True, existing

    if task.status in ("COMMITTED", "ABORTED"):
        raise AppError(409, "TASK_TERMINATED", f"任务已处于终态 `{task.status}`，拒绝追加新事件 `{etype}`")

    if etype == "CLIENT_FETCHED":
        if task.status not in ("CREATED", "PACKAGE_READY", "CLIENT_FETCHED"):
            raise AppError(409, "INVALID_STATE_TRANSITION", f"当前状态 `{task.status}` 不允许上报 CLIENT_FETCHED")
        task.status = "CLIENT_FETCHED"

    elif etype == "BEGIN":
        if task.status not in ("CREATED", "PACKAGE_READY", "CLIENT_FETCHED", "FAILED"):
            raise AppError(409, "INVALID_STATE_TRANSITION", f"当前状态 `{task.status}` 不允许上报 BEGIN")
        # Increment attempt_id so prior attempt's DATA frames can NEVER satisfy new attempt's ACKs
        task.attempt_id += 1
        task.status = "TRANSFERRING"
        task.confirmed_offset = 0
        task.last_seq = 0

    elif etype == "RESUME":
        if task.status not in ("FAILED", "TRANSFERRING"):
            raise AppError(409, "INVALID_STATE_TRANSITION", f"当前状态 `{task.status}` 不允许 RESUME 续传")
        if offset != task.confirmed_offset:
            raise AppError(
                409,
                "OFFSET_MISMATCH",
                f"续传偏移不一致：上报 offset={offset} != 服务端已确认偏移 {task.confirmed_offset}",
            )
        # If disconnected after DATA but before ACK, bump attempt_id while preserving confirmed_offset & last_seq
        # so client can re-transmit DATA(seq=last_seq+1) cleanly without allowing old-attempt ACK replay.
        dangling_data = (
            db.query(DownloadEvent)
            .filter(
                DownloadEvent.task_id == task.id,
                DownloadEvent.attempt_id == task.attempt_id,
                DownloadEvent.event_type == "DATA",
                DownloadEvent.seq > task.last_seq,
            )
            .first()
        )
        if dangling_data:
            task.attempt_id += 1
        task.status = "TRANSFERRING"

    elif etype == "DATA":
        if task.status != "TRANSFERRING":
            raise AppError(409, "INVALID_STATE_TRANSITION", f"当前状态 `{task.status}` 不允许上报 DATA")
        if seq != task.last_seq + 1:
            raise AppError(409, "SEQ_MISMATCH", f"分块序号错误：期望 seq={task.last_seq + 1}，收到 seq={seq}")

        # Prevent conflicting duplicate DATA for the same (attempt_id, seq) with a different event_key
        dup_data = (
            db.query(DownloadEvent)
            .filter(
                DownloadEvent.task_id == task.id,
                DownloadEvent.attempt_id == task.attempt_id,
                DownloadEvent.event_type == "DATA",
                DownloadEvent.seq == seq,
            )
            .first()
        )
        if dup_data:
            raise AppError(
                409,
                "DUPLICATE_DATA_SEQ",
                f"当前传输轮次 attempt={task.attempt_id} 已存在 seq={seq} 的 DATA 帧，拒绝重复或冲突写入",
            )

        start = task.confirmed_offset
        end = offset
        if end <= start or end > task.total_bytes:
            raise AppError(
                409,
                "OFFSET_MISMATCH",
                f"分块偏移非法：offset={end} 必须位于 ({start}, {task.total_bytes}]",
            )
        expected_len = end - start
        if chunk_size and chunk_size != expected_len:
            raise AppError(409, "CHUNK_SIZE_MISMATCH", f"分块长度不一致：chunk_size={chunk_size} != {expected_len}")
        chunk_size = expected_len

        # MANDATORY CRC32 verification on every DATA chunk (cannot be skipped by omitting crc32!)
        if not crc32 or not crc32.strip():
            raise AppError(409, "CRC_REQUIRED", f"DATA 帧 (seq={seq}) 必须提供非空 crc32 校验码")
        pkg_bytes = _load_release_bytes(db, task.release_id)
        if not pkg_bytes:
            raise AppError(404, "PACKAGE_FILE_MISSING", "发布包文件缺失，无法校验切片 CRC32")
        expected_crc = _crc32_hex(pkg_bytes[start:end])
        if crc32.lower().strip() != expected_crc:
            raise AppError(
                409,
                "CRC_MISMATCH",
                f"分块 CRC32 校验失败 (seq={seq}): 收到 {crc32} != 期望 {expected_crc}",
            )

    elif etype == "ACK":
        if task.status != "TRANSFERRING":
            raise AppError(409, "INVALID_STATE_TRANSITION", f"当前状态 `{task.status}` 不允许上报 ACK")
        if seq != task.last_seq + 1:
            raise AppError(409, "SEQ_MISMATCH", f"ACK 序号错误：期望 seq={task.last_seq + 1}，收到 seq={seq}")
        # Match DATA strictly within the CURRENT attempt_id!
        data_ev = (
            db.query(DownloadEvent)
            .filter(
                DownloadEvent.task_id == task.id,
                DownloadEvent.attempt_id == task.attempt_id,
                DownloadEvent.event_type == "DATA",
                DownloadEvent.seq == seq,
                DownloadEvent.offset == offset,
            )
            .first()
        )
        if not data_ev:
            raise AppError(
                409,
                "ACK_WITHOUT_DATA",
                f"收到无当前轮次 (attempt={task.attempt_id}) 对应 DATA 帧的孤立 ACK (seq={seq}, offset={offset})",
            )
        task.confirmed_offset = offset
        task.last_seq = seq
        chunk_size = data_ev.chunk_size

    elif etype == "END":
        if task.status != "TRANSFERRING":
            raise AppError(409, "INVALID_STATE_TRANSITION", f"当前状态 `{task.status}` 不允许上报 END")
        if task.confirmed_offset != task.total_bytes or offset != task.total_bytes:
            raise AppError(
                409,
                "INCOMPLETE_TRANSFER",
                f"传输尚未完成：已确认 {task.confirmed_offset}B / 总大小 {task.total_bytes}B，拒绝 END",
            )
        if not sha256 or (task.expected_sha256 and sha256.lower().strip() != task.expected_sha256.lower()):
            raise AppError(
                409,
                "CHECKSUM_MISMATCH",
                f"整包 SHA-256 校验失败：收到 {sha256 or '(空)'} != 期望 {task.expected_sha256}",
            )
        task.status = "VERIFYING"

    elif etype == "COMMIT":
        if task.status != "VERIFYING":
            raise AppError(
                409,
                "INVALID_STATE_TRANSITION",
                f"提前提交被拒绝：仅在 END 校验通过进入 VERIFYING 后才允许 COMMIT（当前状态: {task.status}）",
            )
        if task.expected_sha256 and (not sha256 or sha256.lower().strip() != task.expected_sha256.lower()):
            raise AppError(409, "CHECKSUM_MISMATCH", "COMMIT 携带的 SHA-256 与发布包摘要不一致")
        task.status = "COMMITTED"
        task.confirmed_offset = task.total_bytes
        task.committed_at = datetime.now(timezone.utc)

    elif etype == "FAILED":
        if task.status not in ("TRANSFERRING", "VERIFYING"):
            raise AppError(
                409,
                "INVALID_STATE_TRANSITION",
                f"当前状态 `{task.status}` 不允许触发 FAILED（仅传输或校验阶段可失败中断）",
            )
        task.status = "FAILED"

    elif etype == "ABORT":
        task.status = "ABORTED"

    ev = DownloadEvent(
        task_id=task.id,
        attempt_id=task.attempt_id,
        event_key=key,
        event_type=etype,
        seq=seq,
        offset=offset,
        chunk_size=chunk_size,
        crc32=(crc32 or "").lower().strip(),
        payload_json=json.dumps({"sha256": sha256, **(detail or {})}, ensure_ascii=False),
    )
    db.add(ev)
    db.commit()
    db.refresh(task)
    db.refresh(ev)
    return False, ev


@router.post("/download-tasks/{task_id}/events")
def report_download_event(
    task_id: int,
    body: ReportDownloadEventRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request)
    task = db.query(DownloadTask).filter(DownloadTask.id == task_id).first()
    if not task:
        raise AppError(404, "TASK_NOT_FOUND", "下载任务不存在")
    assert_project_scope(db, user, task.project_id, pid)
    if user.role != "B" and task.created_by != user.id:
        raise AppError(403, "FORBIDDEN", "无权上报其他用户的下载任务事件")

    idempotent_hit, ev = _apply_download_event(
        db=db,
        task=task,
        event_type=body.event_type,
        seq=body.seq,
        offset=body.offset,
        chunk_size=body.chunk_size,
        crc32=body.crc32,
        sha256=body.sha256,
        event_key=body.event_key,
        detail=body.detail,
    )
    write_audit(
        db,
        request,
        user,
        "download_event",
        "download_task",
        str(task.id),
        {
            "attempt_id": task.attempt_id,
            "event_type": ev.event_type,
            "seq": ev.seq,
            "offset": ev.offset,
            "crc32": ev.crc32,
            "idempotent": idempotent_hit,
            "status": task.status,
        },
        200,
    )
    return {
        "idempotent": idempotent_hit,
        "task_status": task.status,
        "attempt_id": task.attempt_id,
        "confirmed_offset": task.confirmed_offset,
        "last_seq": task.last_seq,
        "event": {
            "id": ev.id,
            "attempt_id": ev.attempt_id,
            "event_key": ev.event_key,
            "event_type": ev.event_type,
            "seq": ev.seq,
            "offset": ev.offset,
            "chunk_size": ev.chunk_size,
            "crc32": ev.crc32,
        },
    }


def _append_run_logs(db: Session, project_id: int, device_id: int, logs: List[dict]):
    for item in logs:
        db.add(
            RunLog(
                project_id=project_id,
                device_id=device_id,
                level=item.get("level", "INFO"),
                message=redact_sensitive(str(item.get("message", ""))),
            )
        )
    db.commit()
    total = db.query(RunLog).filter(RunLog.device_id == device_id).count()
    if total > config.RING_LOG_LIMIT:
        excess = total - config.RING_LOG_LIMIT
        old_ids = [
            r.id
            for r in db.query(RunLog.id)
            .filter(RunLog.device_id == device_id)
            .order_by(RunLog.id.asc())
            .limit(excess)
            .all()
        ]
        if old_ids:
            db.query(RunLog).filter(RunLog.id.in_(old_ids)).delete(synchronize_session=False)
            db.commit()


@router.post("/device/simulate")
def simulate_device_deploy(
    body: SimulateDeviceRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)
    rel = db.query(ReleasePackage).filter(ReleasePackage.id == body.release_id).first()
    if not rel:
        raise AppError(404, "RELEASE_NOT_FOUND", "发布包不存在")
    assert_project_scope(db, user, rel.project_id, pid)
    if not _can_access_release(db, user, rel):
        raise AppError(403, "FORBIDDEN", "无权模拟下发其他用户的发布包")

    device = db.query(Device).filter(Device.id == body.device_id).first()
    if not device:
        raise AppError(404, "DEVICE_NOT_FOUND", "设备不存在")
    assert_project_scope(db, user, device.project_id, rel.project_id)
    if device.capability_version != rel.capability_version:
        raise AppError(409, "CAPABILITY_VERSION_MISMATCH", "设备能力版本与发布包不匹配")

    pkg_bytes = _load_release_bytes(db, rel.id)
    if not pkg_bytes:
        raise AppError(404, "PACKAGE_FILE_MISSING", "发布包文件缺失")

    total_bytes = len(pkg_bytes)
    expected_sha = _sha256_bytes(pkg_bytes)
    chunk_size = max(64, min(body.chunk_size, 200))

    task = DownloadTask(
        project_id=rel.project_id,
        release_id=rel.id,
        device_id=device.id,
        status="PACKAGE_READY",
        attempt_id=0,
        total_bytes=total_bytes,
        confirmed_offset=0,
        last_seq=0,
        expected_sha256=expected_sha,
        created_by=user.id,
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    timeline = []
    _apply_download_event(db, task, "CLIENT_FETCHED", 0, 0, 0, None, None, "CLIENT_FETCHED:0:0", {"note": "HTTP 拉包完成"})
    timeline.append("[CLIENT_FETCHED] 模拟中继已拉取发布包 ZIP (HTTP拉包不代表设备提交成功)")

    _apply_download_event(db, task, "BEGIN", 0, 0, 0, None, None, "BEGIN:a1:0:0", {"mtu": 247, "chunk_size": chunk_size})
    timeline.append(f"[BEGIN] 协商 MTU=247, 特征缓冲上限=200B, 分块={chunk_size}B, 总大小={total_bytes}B")

    rx_buffer = bytearray()
    offset = 0
    seq = 1
    interrupted = False
    half = max(chunk_size, total_bytes // 2)

    while offset < total_bytes:
        chunk = pkg_bytes[offset : offset + chunk_size]
        next_offset = offset + len(chunk)
        chunk_crc = _crc32_hex(chunk)

        _apply_download_event(db, task, "DATA", seq, next_offset, len(chunk), chunk_crc, None, f"DATA:a1:{seq}:{next_offset}", None)
        rx_buffer.extend(chunk)
        _apply_download_event(db, task, "ACK", seq, next_offset, len(chunk), chunk_crc, None, f"ACK:a1:{seq}:{next_offset}", None)
        timeline.append(f"[DATA/ACK] seq={seq} (+{len(chunk)}B) crc32={chunk_crc} offset={next_offset}/{total_bytes}B")
        offset = next_offset
        seq += 1

        if body.simulate_interrupt and not interrupted and offset >= half and offset < total_bytes:
            interrupted = True
            _apply_download_event(db, task, "FAILED", seq, offset, 0, None, None, f"FAILED:a1:{seq}:{offset}", {"reason": "simulated_ble_disconnect"})
            timeline.append(f"[INTERRUPT] 模拟 BLE 链路中断于 offset={offset}B (状态 -> FAILED)")
            _apply_download_event(db, task, "RESUME", seq, offset, 0, None, None, f"RESUME:a1:{seq}:{offset}", {"resume_from": offset})
            timeline.append(f"[RESUME] 断线重连成功，从设备已确认偏移 offset={offset}B 断点续传")

    device_sha = _sha256_bytes(bytes(rx_buffer))
    _apply_download_event(db, task, "END", seq, total_bytes, 0, None, device_sha, f"END:a1:{seq}:{total_bytes}", {"sha256_verified": True})
    timeline.append(f"[END/VERIFY] 设备端接收缓存独立复算 SHA-256 通过: {device_sha[:16]}...")

    _apply_download_event(db, task, "COMMIT", seq + 1, total_bytes, 0, None, device_sha, f"COMMIT:a1:{seq+1}:{total_bytes}", {"device_ack": True})
    timeline.append("[COMMIT] 收到模拟设备 COMMIT ACK -> 任务状态置为 COMMITTED!")

    sim_logs = [
        {"level": "INFO", "message": f"[SIM-PLC] Verified release {rel.release_id} (sha256={device_sha[:12]})"},
        {"level": "INFO", "message": f"[SIM-PLC] Started main.py on {device.board} (cap={device.capability_version})"},
        {"level": "INFO", "message": "[SIM-PLC] [CTRL] Temp: 42.3 C -> Heater ON (GPIO12=1), Fan OFF (GPIO16=0)"},
        {"level": "INFO", "message": "[SIM-PLC] [CTRL] Temp: 56.8 C -> Heater OFF (GPIO12=0), Fan 60% (PWM=614)"},
        {"level": "INFO", "message": "[SIM-PLC] [HEALTH] E-STOP GPIO4=HIGH (Normal), Free RAM=198KB"},
    ]
    _append_run_logs(db, rel.project_id, device.id, sim_logs)

    write_audit(
        db,
        request,
        user,
        "device_simulate_deploy",
        "download_task",
        str(task.id),
        {"release_id": rel.release_id, "simulate_interrupt": body.simulate_interrupt, "final_status": task.status},
        200,
    )

    events = db.query(DownloadEvent).filter(DownloadEvent.task_id == task.id).order_by(DownloadEvent.id.asc()).all()
    return {
        "task": serialize_task(task, events),
        "timeline": timeline,
        "device_logs": sim_logs,
        "simulated": True,
        "note": "网页版模拟设备桩闭环完成（逐块 CRC32 + 设备端缓存 SHA-256，未接真机烧录）",
    }


@router.post("/run-logs")
def report_run_logs(
    body: BatchRunLogsRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)
    device = db.query(Device).filter(Device.id == body.device_id).first()
    if not device:
        raise AppError(404, "DEVICE_NOT_FOUND", "设备不存在")
    assert_project_scope(db, user, device.project_id, pid)

    items = [{"level": x.level, "message": x.message} for x in body.logs]
    _append_run_logs(db, device.project_id, device.id, items)
    write_audit(db, request, user, "run_logs_report", "device", str(device.id), {"count": len(items)}, 200)
    return {"accepted": len(items), "ring_limit": config.RING_LOG_LIMIT}


@router.get("/run-logs")
def get_run_logs(
    request: Request,
    device_id: int = 1,
    limit: int = Query(50, ge=1, le=500),
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise AppError(404, "DEVICE_NOT_FOUND", "设备不存在")
    assert_project_scope(db, user, device.project_id, pid)

    rows = (
        db.query(RunLog)
        .filter(RunLog.device_id == device_id)
        .order_by(RunLog.id.desc())
        .limit(limit)
        .all()
    )
    return {
        "items": [
            {
                "id": r.id,
                "project_id": r.project_id,
                "device_id": r.device_id,
                "level": r.level,
                "message": r.message,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in reversed(rows)
        ]
    }


@router.post("/runtime-actions")
def execute_runtime_action(
    body: RuntimeActionRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)
    device = db.query(Device).filter(Device.id == body.device_id).first()
    if not device:
        raise AppError(404, "DEVICE_NOT_FOUND", "设备不存在")
    assert_project_scope(db, user, device.project_id, pid)

    act = body.action.lower()
    if act not in ("start", "stop", "repl", "status"):
        raise AppError(400, "INVALID_ACTION", "action 必须为 start / stop / repl / status")

    # Reflect real latest committed release & persisted runtime state in simulated device response
    last_task = (
        db.query(DownloadTask)
        .filter(DownloadTask.device_id == device.id, DownloadTask.status == "COMMITTED")
        .order_by(DownloadTask.id.desc())
        .first()
    )
    last_state_action = (
        db.query(RuntimeAction)
        .filter(RuntimeAction.device_id == device.id, RuntimeAction.action.in_(("start", "stop")))
        .order_by(RuntimeAction.id.desc())
        .first()
    )
    current_state = "RUNNING" if (last_state_action and last_state_action.action == "start") else "STOPPED"
    rel_tag = f"task#{last_task.id}" if last_task else "unflashed"

    result_map = {
        "start": f"[SIM-PLC] MicroPython main.py 已启动运行 ({rel_tag}, simulated)",
        "stop": "[SIM-PLC] MicroPython 用户循环已停止，所有继电器安全复位为 0 (simulated)",
        "status": f"[SIM-PLC] {current_state} | Board={device.board} | Cap={device.capability_version} | Release={rel_tag} (simulated)",
        "repl": f">>> {redact_sensitive(body.payload or 'print(1+1)')}\n[SIM-REPL] OK (simulated on {device.device_uid})",
    }
    res_text = result_map[act]
    rec = RuntimeAction(
        project_id=device.project_id,
        device_id=device.id,
        action=act,
        payload=redact_sensitive(body.payload),
        result=res_text,
        user_id=user.id,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)

    _append_run_logs(db, device.project_id, device.id, [{"level": "INFO", "message": f"[ACTION:{act.upper()}] {res_text}"}])
    write_audit(db, request, user, f"runtime_{act}", "device", str(device.id), {"result": res_text}, 200)
    return {"id": rec.id, "action": act, "result": res_text, "simulated": True, "created_at": rec.created_at.isoformat()}
