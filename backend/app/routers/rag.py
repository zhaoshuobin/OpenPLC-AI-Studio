import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import config
from app.auth import (
    assert_project_scope,
    enforce_rate_limit,
    get_current_user,
    resolve_project_id,
    write_audit,
)
from app.database import get_db
from app.exceptions import AppError
from app.models import RagDocument, RagDocumentVersion, User
from app.services.rag_service import (
    extract_industry_tags,
    index_document_chunks,
    make_restricted_snippet,
    search_rag_docs,
)

router = APIRouter(prefix="/api/rag", tags=["RAG Knowledge Base"])

ALLOWED_EXTS = {".md", ".txt", ".json"}
STREAM_CHUNK_SIZE = 65536


class UpdateRagDocRequest(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    version: Optional[str] = None
    board: Optional[str] = None
    firmware: Optional[str] = None
    industry_tags: Optional[List[str]] = None


def _bump_version(ver: str) -> str:
    v = (ver or "v1.0.0").strip()
    parts = v.lstrip("vV").split(".")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return f"v{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    return f"{v}.1"


def _sanitize_filename(raw_name: str, fallback: str = "upload.md") -> str:
    """Block POSIX/Windows path traversal (/, \\, ..) and control chars in filenames."""
    base = Path((raw_name or fallback).replace("\\", "/")).name
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", base).strip("._")
    if not cleaned or ".." in cleaned:
        return fallback
    return cleaned[:120]


def _safe_storage_path(name: str) -> Path:
    base_dir = config.FILES_DIR.resolve()
    target = (base_dir / name).resolve()
    if base_dir not in target.parents:
        raise AppError(400, "INVALID_FILENAME", "非法文件名路径，已拦截")
    return target


def _build_content_disposition(filename: str) -> str:
    safe = _sanitize_filename(filename, "document.txt")
    ascii_fallback = re.sub(r"[^A-Za-z0-9._\-]+", "_", safe).strip("._") or "document.txt"
    utf8_encoded = quote(safe, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_encoded}'


async def _read_upload_limited(upload: UploadFile, max_bytes: int) -> bytes:
    """Stream-read upload file in chunks to prevent memory exhaustion / OOM."""
    chunks: List[bytes] = []
    total = 0
    while True:
        buf = await upload.read(STREAM_CHUNK_SIZE)
        if not buf:
            break
        total += len(buf)
        if total > max_bytes:
            raise AppError(413, "PAYLOAD_TOO_LARGE", f"文件大小超出限制 ({max_bytes} bytes)")
        chunks.append(buf)
    return b"".join(chunks)


@router.post("/upload")
async def upload_rag_doc(
    request: Request,
    scope: str = Form("public"),
    title: str = Form(""),
    version: str = Form("v1.0.0"),
    board: str = Form("AI-PLC-S3-V2"),
    firmware: str = Form("v2.1.0"),
    project_id: Optional[int] = Form(None),
    industry_tags: str = Form(""),
    content: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    enforce_rate_limit(request, bucket="rag_upload")
    if not user.can_upload:
        write_audit(db, request, user, "rag_upload_denied", "rag", "", {"reason": "can_upload=False"}, 403)
        raise AppError(403, "FORBIDDEN", "当前账号没有上传知识库权限")
    if scope not in ("public", "private"):
        raise AppError(400, "INVALID_SCOPE", "scope 必须为 public 或 private")

    pid = resolve_project_id(db, user, request, project_id)

    filename = "inline.md"
    raw_bytes = b""
    if file is not None:
        raw_filename = file.filename or "upload.md"
        if ".." in raw_filename or "/" in raw_filename or "\\" in raw_filename:
            # Strip path safely and reject overt traversal attempts
            if ".." in raw_filename.replace("\\", "/").split("/"):
                raise AppError(400, "INVALID_FILENAME", "文件名包含非法路径穿越片段 `..`")
        filename = _sanitize_filename(raw_filename, "upload.md")
        ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext not in ALLOWED_EXTS:
            raise AppError(422, "UNSUPPORTED_FILE_TYPE", f"仅支持 {', '.join(sorted(ALLOWED_EXTS))} 格式文件")
        raw_bytes = await _read_upload_limited(file, config.MAX_UPLOAD_BYTES)
    elif content is not None:
        raw_bytes = content.encode("utf-8")
        if len(raw_bytes) > config.MAX_UPLOAD_BYTES:
            raise AppError(413, "PAYLOAD_TOO_LARGE", f"内容大小超出限制 ({config.MAX_UPLOAD_BYTES} bytes)")
    else:
        raise AppError(400, "MISSING_CONTENT", "请上传文件或提供文本内容")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("gbk", errors="replace")

    if not text.strip():
        raise AppError(422, "EMPTY_CONTENT", "文档正文不能为空或仅包含空白字符")

    doc_title = title.strip() or filename
    checksum = hashlib.sha256(raw_bytes).hexdigest()
    extra_tags = [t.strip() for t in industry_tags.split(",") if t.strip()]
    tags = extract_industry_tags(f"{doc_title}\n{text}", extra_tags)

    safe_name = f"{scope}_{int(datetime.now(timezone.utc).timestamp())}_{checksum[:8]}_{filename}"
    storage_path = _safe_storage_path(safe_name)
    storage_path.write_bytes(raw_bytes)

    doc = RagDocument(
        project_id=pid,
        scope=scope,
        owner_id=user.id,
        title=doc_title,
        current_version=version.strip() or "v1.0.0",
        board=board.strip(),
        firmware=firmware.strip(),
        industry_tags_json=json.dumps(tags, ensure_ascii=False),
        checksum=checksum,
        filename=filename,
        storage_path=str(storage_path),
        content_text=text,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    db.add(
        RagDocumentVersion(
            doc_id=doc.id,
            version=doc.current_version,
            title=doc.title,
            board=doc.board,
            firmware=doc.firmware,
            industry_tags_json=doc.industry_tags_json,
            checksum=doc.checksum,
            content_text=doc.content_text,
            storage_path=doc.storage_path,
            modified_by=user.id,
        )
    )
    index_document_chunks(db, doc)
    db.commit()

    write_audit(
        db,
        request,
        user,
        "rag_upload",
        "rag_doc",
        str(doc.id),
        {"project_id": pid, "scope": scope, "title": doc.title, "version": doc.current_version, "tags": tags},
        200,
    )
    return {
        "id": doc.id,
        "project_id": doc.project_id,
        "scope": doc.scope,
        "owner_id": doc.owner_id,
        "title": doc.title,
        "version": doc.current_version,
        "board": doc.board,
        "firmware": doc.firmware,
        "industry_tags": tags,
        "checksum": doc.checksum,
        "snippet": make_restricted_snippet(doc.content_text),
    }


@router.get("/search")
def search_rag(
    request: Request,
    q: str = "",
    scope: Optional[str] = None,
    board: Optional[str] = None,
    firmware: Optional[str] = None,
    version: Optional[str] = None,
    project_id: Optional[int] = None,
    limit: int = Query(10, ge=1, le=500),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    hits = search_rag_docs(
        db=db,
        user=user,
        query=q,
        scope=scope,
        board=board,
        firmware=firmware,
        version=version,
        project_id=pid,
        limit=limit,
    )
    write_audit(
        db,
        request,
        user,
        "rag_search",
        "rag",
        scope or "all",
        {"project_id": pid, "q": q, "board": board, "firmware": firmware, "hit_count": len(hits)},
        200,
    )
    return {"query": q, "count": len(hits), "items": hits}


@router.get("/docs")
def list_rag_docs(
    request: Request,
    scope: Optional[str] = None,
    board: Optional[str] = None,
    firmware: Optional[str] = None,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(RagDocument).filter(RagDocument.project_id == pid)
    if scope in ("public", "private"):
        q = q.filter(RagDocument.scope == scope)
    if board:
        q = q.filter(RagDocument.board == board)
    if firmware:
        q = q.filter(RagDocument.firmware == firmware)
    if user.role != "B":
        q = q.filter((RagDocument.scope == "public") | (RagDocument.owner_id == user.id))

    docs = q.order_by(RagDocument.updated_at.desc()).all()
    items = []
    for d in docs:
        entry = {
            "id": d.id,
            "project_id": d.project_id,
            "scope": d.scope,
            "owner_id": d.owner_id,
            "title": d.title,
            "version": d.current_version,
            "board": d.board,
            "firmware": d.firmware,
            "industry_tags": json.loads(d.industry_tags_json or "[]"),
            "checksum": d.checksum,
            "filename": d.filename,
            "snippet": make_restricted_snippet(d.content_text),
            "restricted": user.role != "B",
            "updated_at": d.updated_at.isoformat() if d.updated_at else None,
        }
        if user.role == "B":
            entry["full_content"] = d.content_text
        items.append(entry)
    return {"items": items}


@router.get("/docs/{doc_id}/versions")
def get_doc_versions(
    doc_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    doc = db.query(RagDocument).filter(RagDocument.id == doc_id).first()
    if not doc:
        raise AppError(404, "DOC_NOT_FOUND", "文档不存在")
    assert_project_scope(db, user, doc.project_id, pid)
    if user.role != "B" and doc.scope == "private" and doc.owner_id != user.id:
        raise AppError(403, "FORBIDDEN", "无权查看其他用户的私有文档版本")

    versions = (
        db.query(RagDocumentVersion)
        .filter(RagDocumentVersion.doc_id == doc_id)
        .order_by(RagDocumentVersion.id.desc())
        .all()
    )
    return {
        "doc_id": doc_id,
        "title": doc.title,
        "items": [
            {
                "id": v.id,
                "version": v.version,
                "title": v.title,
                "board": v.board,
                "firmware": v.firmware,
                "industry_tags": json.loads(v.industry_tags_json or "[]"),
                "checksum": v.checksum,
                "modified_by": v.modified_by,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in versions
        ],
    }


@router.get("/docs/{doc_id}/download")
def download_rag_doc(
    doc_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role != "B" or not user.can_download:
        write_audit(db, request, user, "rag_download_denied", "rag_doc", str(doc_id), {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：A 用户禁止下载知识库原文")

    pid = resolve_project_id(db, user, request, project_id)
    doc = db.query(RagDocument).filter(RagDocument.id == doc_id).first()
    if not doc:
        raise AppError(404, "DOC_NOT_FOUND", "文档不存在")
    assert_project_scope(db, user, doc.project_id, pid)

    write_audit(db, request, user, "rag_download", "rag_doc", str(doc.id), {"version": doc.current_version}, 200)
    disp = _build_content_disposition(f"{doc.id}_{doc.current_version}_{doc.filename}")
    return Response(
        content=doc.content_text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": disp},
    )


@router.patch("/docs/{doc_id}")
def update_rag_doc(
    doc_id: int,
    body: UpdateRagDocRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role != "B":
        write_audit(db, request, user, "rag_modify_denied", "rag_doc", str(doc_id), {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：A 用户禁止修改已上传 RAG 文档")

    pid = resolve_project_id(db, user, request)
    doc = db.query(RagDocument).filter(RagDocument.id == doc_id).first()
    if not doc:
        raise AppError(404, "DOC_NOT_FOUND", "文档不存在")
    assert_project_scope(db, user, doc.project_id, pid)

    new_version = body.version.strip() if body.version else _bump_version(doc.current_version)
    new_title = body.title.strip() if body.title else doc.title
    new_content = body.content if body.content is not None else doc.content_text
    new_board = body.board.strip() if body.board is not None else doc.board
    new_firmware = body.firmware.strip() if body.firmware is not None else doc.firmware
    new_tags = (
        body.industry_tags
        if body.industry_tags is not None
        else extract_industry_tags(f"{new_title}\n{new_content}", json.loads(doc.industry_tags_json or "[]"))
    )

    raw_bytes = new_content.encode("utf-8")
    if len(raw_bytes) > config.MAX_UPLOAD_BYTES:
        raise AppError(413, "PAYLOAD_TOO_LARGE", f"内容大小超出限制 ({config.MAX_UPLOAD_BYTES} bytes)")
    new_checksum = hashlib.sha256(raw_bytes).hexdigest()
    safe_fn = _sanitize_filename(doc.filename, "doc.md")
    new_storage = _safe_storage_path(f"{doc.scope}_v_{_sanitize_filename(new_version, 'v1')}_{new_checksum[:8]}_{safe_fn}")
    new_storage.write_bytes(raw_bytes)

    db.add(
        RagDocumentVersion(
            doc_id=doc.id,
            version=new_version,
            title=new_title,
            board=new_board,
            firmware=new_firmware,
            industry_tags_json=json.dumps(new_tags, ensure_ascii=False),
            checksum=new_checksum,
            content_text=new_content,
            storage_path=str(new_storage),
            modified_by=user.id,
        )
    )

    doc.title = new_title
    doc.current_version = new_version
    doc.board = new_board
    doc.firmware = new_firmware
    doc.industry_tags_json = json.dumps(new_tags, ensure_ascii=False)
    doc.checksum = new_checksum
    doc.content_text = new_content
    doc.storage_path = str(new_storage)
    index_document_chunks(db, doc)
    db.commit()
    db.refresh(doc)

    write_audit(
        db,
        request,
        user,
        "rag_modify",
        "rag_doc",
        str(doc.id),
        {"new_version": new_version, "tags": new_tags},
        200,
    )
    return {
        "id": doc.id,
        "title": doc.title,
        "version": doc.current_version,
        "board": doc.board,
        "firmware": doc.firmware,
        "industry_tags": new_tags,
        "checksum": doc.checksum,
        "message": f"已生成新版本 {new_version}，历史版本完整保留",
    }


@router.get("/export.zip")
def export_rag_zip(
    request: Request,
    scope: str = "private",
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role != "B" or not user.can_download:
        write_audit(db, request, user, "rag_export_denied", "rag", scope, {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：A 用户禁止下载原文或导出 RAG ZIP")

    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(RagDocument).filter(RagDocument.project_id == pid)
    if scope in ("public", "private"):
        q = q.filter(RagDocument.scope == scope)
    docs = q.order_by(RagDocument.id.asc()).all()

    exported_at = datetime.now(timezone.utc).isoformat()
    manifest_docs = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for d in docs:
            safe_fn = _sanitize_filename(d.filename, "doc.md")
            arc_name = f"docs/{d.id}_{_sanitize_filename(d.current_version, 'v1')}_{safe_fn}"
            zf.writestr(arc_name, d.content_text.encode("utf-8"))
            manifest_docs.append(
                {
                    "id": d.id,
                    "scope": d.scope,
                    "owner": d.owner_id,
                    "title": d.title,
                    "version": d.current_version,
                    "board": d.board,
                    "firmware": d.firmware,
                    "tags": json.loads(d.industry_tags_json or "[]"),
                    "checksum": d.checksum,
                    "file": arc_name,
                    "exported_at": exported_at,
                }
            )
        manifest = {
            "exported_by": user.username,
            "exported_at": exported_at,
            "scope": scope,
            "count": len(manifest_docs),
            "documents": manifest_docs,
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

    buf.seek(0)
    write_audit(db, request, user, "rag_export_zip", "rag", scope, {"count": len(manifest_docs), "project_id": pid}, 200)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": _build_content_disposition(f"rag_{scope}_export.zip")},
    )
