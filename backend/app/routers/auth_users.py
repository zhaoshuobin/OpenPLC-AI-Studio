from typing import List, Optional
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import config
from app.auth import (
    clear_session_cookie,
    create_access_token,
    enforce_rate_limit,
    get_current_user,
    get_user_accessible_project_ids,
    hash_password,
    require_admin,
    set_session_cookie,
    try_resolve_user_from_request,
    verify_password,
    write_audit,
)
from app.database import get_db
from app.exceptions import AppError
from app.models import Project, ProjectMember, RagChunk, RagDocument, User

router = APIRouter(prefix="/api", tags=["Auth & Users & Projects"])


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(..., min_length=6, max_length=64)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=4, max_length=64)
    role: str = Field(default="A", pattern="^(A|B)$")
    can_upload: bool = True
    can_download: bool = False
    can_generate: bool = True
    quota_usd: float = Field(default=1.0, ge=0.0)
    project_ids: Optional[List[int]] = None


class UpdatePermissionsRequest(BaseModel):
    can_upload: Optional[bool] = None
    can_download: Optional[bool] = None
    can_generate: Optional[bool] = None
    active: Optional[bool] = None
    quota_usd: Optional[float] = None


class CreateProjectRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    description: str = ""
    tenant_key: str = "tenant-default"


class AddProjectMemberRequest(BaseModel):
    user_id: int
    role_in_project: str = Field(default="member", pattern="^(owner|member)$")


def serialize_user(u: User) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "role": u.role,
        "can_upload": u.can_upload,
        "can_download": u.can_download,
        "can_generate": u.can_generate,
        "active": u.active,
        "quota_usd": u.quota_usd,
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


def _transfer_private_rag_to_admin(db: Session, target_id: int, admin_id: int) -> int:
    transferred = (
        db.query(RagDocument)
        .filter(RagDocument.owner_id == target_id, RagDocument.scope == "private")
        .update({RagDocument.owner_id: admin_id})
    )
    db.query(RagChunk).filter(RagChunk.owner_id == target_id, RagChunk.scope == "private").update(
        {RagChunk.owner_id: admin_id}
    )
    return int(transferred or 0)


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    login_limit = (
        config.AUTH_LOGIN_RATE_LIMIT
        if config.PUBLIC_DEMO_RATE_LIMIT <= 0
        else min(config.AUTH_LOGIN_RATE_LIMIT, config.PUBLIC_DEMO_RATE_LIMIT)
    )
    enforce_rate_limit(request, bucket="auth_login", limit_per_min=login_limit)

    user = db.query(User).filter(User.username == body.username).first()
    if not user or not verify_password(body.password, user.password_hash):
        write_audit(db, request, user, "login_failed", "user", body.username, {"reason": "bad_credentials"}, 401)
        raise AppError(401, "INVALID_CREDENTIALS", "用户名或密码错误")
    if not user.active:
        write_audit(db, request, user, "login_blocked", "user", str(user.id), {"reason": "user_disabled"}, 401)
        raise AppError(401, "USER_DISABLED", "该账号已被禁用，无法登录")

    token = create_access_token(user)
    set_session_cookie(response, token)
    write_audit(db, request, user, "login", "user", str(user.id), {"role": user.role}, 200)
    return {
        "access_token": token,
        "token_type": "bearer",
        "auth_modes": ["cookie_httponly", "bearer"],
        "user": serialize_user(user),
    }


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    """Always clear HttpOnly session cookie even with missing/expired/invalid token, and revoke valid JWTs."""
    clear_session_cookie(response)
    user = try_resolve_user_from_request(request, db)
    revoked = False
    if user is not None:
        user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
        db.commit()
        revoked = True
    write_audit(
        db,
        request,
        user,
        "logout",
        "user",
        str(user.id) if user else "anonymous",
        {"token_revoked": revoked},
        200,
    )
    return {"message": "已安全退出登录并清除会话 Cookie", "token_revoked": revoked}


@router.post("/auth/change-password")
def change_password(
    body: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cp_limit = (
        config.AUTH_LOGIN_RATE_LIMIT
        if config.PUBLIC_DEMO_RATE_LIMIT <= 0
        else min(config.AUTH_LOGIN_RATE_LIMIT, config.PUBLIC_DEMO_RATE_LIMIT)
    )
    enforce_rate_limit(request, bucket="auth_change_password", limit_per_min=cp_limit)

    if not verify_password(body.old_password, user.password_hash):
        write_audit(db, request, user, "change_password_failed", "user", str(user.id), {"reason": "bad_old_password"}, 400)
        raise AppError(400, "INVALID_OLD_PASSWORD", "原密码校验失败")

    user.password_hash = hash_password(body.new_password)
    user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
    db.commit()
    db.refresh(user)

    new_token = create_access_token(user)
    set_session_cookie(response, new_token)
    write_audit(db, request, user, "change_password", "user", str(user.id), {"token_version": user.token_version}, 200)
    return {
        "message": "密码修改成功，旧会话已吊销并签发新凭证",
        "access_token": new_token,
        "token_type": "bearer",
    }


@router.get("/me")
def get_me(user: User = Depends(get_current_user)):
    return serialize_user(user)


@router.get("/users")
def list_users(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(User).order_by(User.id.asc()).all()
    return {"items": [serialize_user(u) for u in users]}


@router.post("/users")
def create_user(
    body: CreateUserRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if db.query(User).filter(User.username == body.username).first():
        raise AppError(409, "USER_EXISTS", f"用户名 {body.username} 已存在")

    # Resolve target project memberships BEFORE creating user so invalid project_ids fail atomically
    target_project_ids: List[int] = []
    if body.project_ids is not None:
        seen_pids = set()
        for pid in body.project_ids:
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
            proj = db.query(Project).filter(Project.id == pid).first()
            if not proj:
                raise AppError(404, "PROJECT_NOT_FOUND", f"指定的项目 #{pid} 不存在")
            target_project_ids.append(pid)
    else:
        header_val = (request.headers.get("X-Project-ID") or "").strip()
        picked_proj = None
        if header_val.isdigit() and int(header_val) > 0:
            picked_proj = db.query(Project).filter(Project.id == int(header_val)).first()
        if not picked_proj:
            picked_proj = db.query(Project).order_by(Project.id.asc()).first()
        if picked_proj:
            target_project_ids.append(picked_proj.id)

    u = User(
        username=body.username,
        password_hash=hash_password(body.password),
        role=body.role,
        can_upload=body.can_upload,
        can_download=body.can_download if body.role == "B" else False,
        can_generate=body.can_generate,
        active=True,
        quota_usd=body.quota_usd,
    )
    db.add(u)
    db.commit()
    db.refresh(u)

    for pid in target_project_ids:
        db.add(ProjectMember(project_id=pid, user_id=u.id, role_in_project="member"))
    if target_project_ids:
        db.commit()

    write_audit(
        db,
        request,
        admin,
        "user_create",
        "user",
        str(u.id),
        {"username": u.username, "role": u.role, "project_ids": target_project_ids},
        200,
    )
    return serialize_user(u)


@router.delete("/users/{user_id}")
def disable_user(
    user_id: int,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise AppError(404, "USER_NOT_FOUND", "目标用户不存在")
    if target.id == admin.id:
        raise AppError(400, "CANNOT_DISABLE_SELF", "管理员不能禁用自己")

    target.active = False
    target.token_version = int(getattr(target, "token_version", 1) or 1) + 1
    transferred = _transfer_private_rag_to_admin(db, target.id, admin.id)
    db.commit()
    write_audit(
        db,
        request,
        admin,
        "user_disable",
        "user",
        str(target.id),
        {"disabled_username": target.username, "transferred_private_rag_count": transferred},
        200,
    )
    return {
        "message": f"用户 {target.username} 已逻辑禁用，其名下 {transferred} 份私有 RAG 已自动归属管理员 {admin.username}",
        "user": serialize_user(target),
        "transferred_private_rag_count": transferred,
    }


@router.patch("/users/{user_id}/permissions")
def update_user_permissions(
    user_id: int,
    body: UpdatePermissionsRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise AppError(404, "USER_NOT_FOUND", "目标用户不存在")

    if body.active is False and target.id == admin.id:
        raise AppError(400, "CANNOT_DISABLE_SELF", "管理员不能禁用自己")

    if body.quota_usd is not None and body.quota_usd < 0:
        raise AppError(422, "INVALID_QUOTA", "用户配额 quota_usd 必须 >= 0")

    if target.role == "A" and body.can_download is True:
        raise AppError(400, "INVALID_PERMISSION", "角色 A 严格禁止授予原文下载/导出权限 (can_download 必须为 False)")

    changes = {}
    transferred = 0
    for field in ("can_upload", "can_download", "can_generate", "active", "quota_usd"):
        val = getattr(body, field)
        if val is not None:
            if field == "can_download" and target.role == "A":
                val = False
            setattr(target, field, val)
            changes[field] = val

    if body.active is False:
        target.token_version = int(getattr(target, "token_version", 1) or 1) + 1
        transferred = _transfer_private_rag_to_admin(db, target.id, admin.id)
        changes["transferred_private_rag_count"] = transferred

    db.commit()
    db.refresh(target)
    write_audit(db, request, admin, "user_permission_update", "user", str(target.id), changes, 200)
    out = serialize_user(target)
    if body.active is False:
        out["transferred_private_rag_count"] = transferred
    return out


@router.get("/projects")
def list_projects(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    allowed_ids = get_user_accessible_project_ids(db, user)
    if not allowed_ids:
        return {"items": []}
    projects = db.query(Project).filter(Project.id.in_(allowed_ids)).order_by(Project.id.asc()).all()
    return {
        "items": [
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "tenant_key": p.tenant_key,
                "owner_id": p.owner_id,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in projects
        ]
    }


@router.post("/projects")
def create_project(
    body: CreateProjectRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    p = Project(
        name=body.name,
        description=body.description,
        tenant_key=body.tenant_key,
        owner_id=user.id,
    )
    db.add(p)
    db.commit()
    db.refresh(p)

    db.add(ProjectMember(project_id=p.id, user_id=user.id, role_in_project="owner"))
    db.commit()

    write_audit(db, request, user, "project_create", "project", str(p.id), {"name": p.name}, 200)
    return {
        "id": p.id,
        "name": p.name,
        "description": p.description,
        "tenant_key": p.tenant_key,
        "owner_id": p.owner_id,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


@router.get("/projects/{project_id}/members")
def list_project_members(
    project_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在")
    members = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == project_id)
        .order_by(ProjectMember.id.asc())
        .all()
    )
    member_user_ids = {m.user_id for m in members}
    if proj.owner_id:
        member_user_ids.add(proj.owner_id)
    users_by_id = (
        {u.id: u for u in db.query(User).filter(User.id.in_(member_user_ids)).all()}
        if member_user_ids
        else {}
    )
    items = []
    seen = set()
    for m in members:
        u = users_by_id.get(m.user_id)
        if not u:
            continue
        seen.add(u.id)
        items.append(
            {
                "user_id": u.id,
                "username": u.username,
                "role": u.role,
                "active": u.active,
                "role_in_project": m.role_in_project,
                "is_owner": u.id == proj.owner_id,
            }
        )
    if proj.owner_id and proj.owner_id not in seen and proj.owner_id in users_by_id:
        u = users_by_id[proj.owner_id]
        items.insert(
            0,
            {
                "user_id": u.id,
                "username": u.username,
                "role": u.role,
                "active": u.active,
                "role_in_project": "owner",
                "is_owner": True,
            },
        )
    return {"project_id": project_id, "items": items}


@router.post("/projects/{project_id}/members")
def add_project_member(
    project_id: int,
    body: AddProjectMemberRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在")
    target = db.query(User).filter(User.id == body.user_id).first()
    if not target:
        raise AppError(404, "USER_NOT_FOUND", "目标用户不存在")
    existing = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == project_id, ProjectMember.user_id == body.user_id)
        .first()
    )
    if existing:
        existing.role_in_project = body.role_in_project
    else:
        db.add(ProjectMember(project_id=project_id, user_id=body.user_id, role_in_project=body.role_in_project))
    db.commit()
    write_audit(db, request, admin, "project_member_add", "project", str(project_id), {"user_id": body.user_id}, 200)
    return {"project_id": project_id, "user_id": body.user_id, "role_in_project": body.role_in_project}


@router.delete("/projects/{project_id}/members/{user_id}")
def remove_project_member(
    project_id: int,
    user_id: int,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在")
    if proj.owner_id == user_id:
        raise AppError(400, "CANNOT_REMOVE_OWNER", "无法移除项目所有者，请先转移项目归属")
    membership = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == project_id, ProjectMember.user_id == user_id)
        .first()
    )
    if not membership:
        raise AppError(404, "MEMBER_NOT_FOUND", "该用户不是此项目的成员")
    db.delete(membership)
    db.commit()
    write_audit(db, request, admin, "project_member_remove", "project", str(project_id), {"user_id": user_id}, 200)
    return {"removed": True, "project_id": project_id, "user_id": user_id}
