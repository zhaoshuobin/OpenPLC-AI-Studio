import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import socket
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import jwt
from fastapi import Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app import config
from app.database import get_db
from app.exceptions import AppError, get_request_id, redact_sensitive
from app.models import AuditLog, Project, ProjectMember, User

bearer_scheme = HTTPBearer(auto_error=False)

_rate_lock = threading.Lock()
_rate_buckets: Dict[Tuple[str, str], Deque[float]] = {}


def reset_rate_limiter():
    with _rate_lock:
        _rate_buckets.clear()


def _prune_expired_unlocked(now: float) -> int:
    """Remove expired timestamps and evict empty buckets (caller MUST hold _rate_lock)."""
    cutoff = now - 60.0
    evicted = 0
    for k in list(_rate_buckets.keys()):
        q = _rate_buckets[k]
        while q and q[0] < cutoff:
            q.popleft()
        if not q:
            del _rate_buckets[k]
            evicted += 1
    return evicted


def prune_expired_rate_buckets(now: Optional[float] = None) -> int:
    ts = time.monotonic() if now is None else now
    with _rate_lock:
        return _prune_expired_unlocked(ts)


def _extract_client_ip(request: Request) -> str:
    if config.TRUST_PROXY_HEADERS:
        xff = (request.headers.get("X-Forwarded-For") or "").strip()
        if xff:
            first_ip = xff.split(",")[0].strip()
            if first_ip:
                return first_ip
    return request.client.host if request.client else "unknown"


def enforce_rate_limit(request: Request, bucket: str = "default", limit_per_min: Optional[int] = None):
    limit = config.PUBLIC_DEMO_RATE_LIMIT if limit_per_min is None else limit_per_min
    if limit <= 0:
        return
    client_ip = _extract_client_ip(request)
    key = (client_ip, bucket)
    now = time.monotonic()
    cutoff = now - 60.0

    with _rate_lock:
        if len(_rate_buckets) >= config.RATE_LIMIT_MAX_BUCKETS:
            _prune_expired_unlocked(now)

        q = _rate_buckets.get(key)
        if q is not None:
            while q and q[0] < cutoff:
                q.popleft()
            if not q:
                del _rate_buckets[key]
                q = None

        if q is not None and len(q) >= limit:
            raise AppError(
                429,
                "RATE_LIMITED",
                f"请求过于频繁，请稍后重试（每分钟限流 {limit} 次）",
                details={"bucket": bucket, "limit_per_min": limit},
            )

        if q is None:
            q = deque()
            _rate_buckets[key] = q
        q.append(now)


def hash_password(password: str) -> str:
    salt = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"pbkdf2_sha256${salt}${dk}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, dk = stored.split("$", 2)
        computed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
        return hmac.compare_digest(computed, dk)
    except Exception:
        return False


def create_access_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "tv": int(getattr(user, "token_version", 1) or 1),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=config.JWT_EXPIRE_HOURS)).timestamp()),
    }
    return jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)


def set_session_cookie(response: Response, token: str):
    response.set_cookie(
        key=config.COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="strict",
        secure=config.COOKIE_SECURE,
        max_age=config.JWT_EXPIRE_HOURS * 3600,
        path="/",
    )


def clear_session_cookie(response: Response):
    response.delete_cookie(
        key=config.COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="strict",
        secure=config.COOKIE_SECURE,
    )


def _extract_raw_token(
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials] = None,
) -> Optional[str]:
    if creds and creds.credentials:
        return creds.credentials
    auth_hdr = (request.headers.get("Authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        tok = auth_hdr[7:].strip()
        if tok:
            return tok
    cookie_token = request.cookies.get(config.COOKIE_NAME)
    if cookie_token:
        return cookie_token
    return None


def try_resolve_user_from_request(request: Request, db: Session) -> Optional[User]:
    """Best-effort token decode for logout without raising 401 on missing/expired/invalid tokens."""
    token = _extract_raw_token(request)
    if not token:
        return None
    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
    except Exception:
        return None
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return None
    token_ver = int(payload.get("tv", 1))
    current_ver = int(getattr(user, "token_version", 1) or 1)
    if token_ver != current_ver:
        return None
    return user


def get_current_user(
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    token = _extract_raw_token(request, creds)

    if not token:
        raise AppError(401, "UNAUTHORIZED", "未提供有效会话或认证 Token，请先登录")

    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
        user_id = int(payload.get("sub"))
    except Exception:
        raise AppError(401, "INVALID_TOKEN", "认证会话无效或已过期，请重新登录")

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise AppError(401, "USER_NOT_FOUND", "用户不存在")
    if not user.active:
        raise AppError(401, "USER_DISABLED", "该账号已被管理员禁用，无法访问")
    token_ver = int(payload.get("tv", 1))
    current_ver = int(getattr(user, "token_version", 1) or 1)
    if token_ver != current_ver:
        raise AppError(401, "TOKEN_REVOKED", "认证会话已失效或已退出登录，请重新登录")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "B":
        raise AppError(403, "FORBIDDEN", "权限不足：仅管理员 (B) 可执行此操作")
    return user


def get_user_accessible_project_ids(db: Session, user: User) -> List[int]:
    """Return ordered project IDs accessible to the current user."""
    if user.role == "B":
        return [r[0] for r in db.query(Project.id).order_by(Project.id.asc()).all()]
    owned = {r[0] for r in db.query(Project.id).filter(Project.owner_id == user.id).all()}
    member = {r[0] for r in db.query(ProjectMember.project_id).filter(ProjectMember.user_id == user.id).all()}
    return sorted(owned | member)


def require_project_access(db: Session, user: User, project_id: int) -> Project:
    """Enforce that project exists and the caller is authorized to access it."""
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise AppError(404, "PROJECT_NOT_FOUND", f"项目 #{project_id} 不存在")
    if user.role == "B":
        return proj
    if proj.owner_id == user.id:
        return proj
    membership = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == project_id, ProjectMember.user_id == user.id)
        .first()
    )
    if not membership:
        raise AppError(403, "PROJECT_ACCESS_DENIED", f"无权访问项目 #{project_id}")
    return proj


def resolve_project_id(
    db: Session,
    user: User,
    request: Request,
    explicit_project_id: Optional[int] = None,
) -> int:
    """Always resolve a concrete, authorized project_id (never returns None to prevent cross-project data dumps).

    Priority: X-Project-ID header -> explicit query/body param -> caller's first accessible project.
    """
    header_val = (request.headers.get("X-Project-ID") or "").strip()
    pid: Optional[int] = None
    if header_val:
        try:
            pid = int(header_val)
            if pid <= 0:
                raise ValueError()
        except ValueError:
            raise AppError(400, "INVALID_PROJECT_HEADER", "X-Project-ID 必须为正整数")
        if explicit_project_id is not None and explicit_project_id != pid:
            raise AppError(400, "PROJECT_HEADER_MISMATCH", "X-Project-ID 与参数 project_id 不一致")
    elif explicit_project_id is not None:
        pid = explicit_project_id
    else:
        allowed = get_user_accessible_project_ids(db, user)
        if not allowed:
            raise AppError(403, "NO_PROJECT_ACCESS", "当前账号未加入任何项目，无法访问项目资源")
        pid = allowed[0]

    require_project_access(db, user, pid)
    return pid


def assert_project_scope(db: Session, user: User, resource_project_id: int, active_project_id: int):
    """Verify both membership on the resource's project and exact match with the active project scope."""
    require_project_access(db, user, resource_project_id)
    if resource_project_id != active_project_id:
        raise AppError(404, "RESOURCE_OUT_OF_PROJECT", "当前项目上下文中不存在该资源")


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        (not ip.is_global)
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def resolve_and_validate_external_url(url: str) -> Tuple[str, List[str]]:
    """Strictly validate BYOK base_url against SSRF and return (cleaned_url, verified_public_ips) for IP pinning."""
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise AppError(400, "UNSAFE_BASE_URL", "BYOK X-LLM-Base-URL 仅允许使用 https:// 协议")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname in ("localhost", "localhost.localdomain") or hostname.endswith((".local", ".internal")):
        raise AppError(400, "UNSAFE_BASE_URL", "禁止将 X-LLM-Base-URL 指向本机或内网域名")
    if parsed.username or parsed.password:
        raise AppError(400, "UNSAFE_BASE_URL", "X-LLM-Base-URL 禁止包含嵌入凭据")
    if parsed.query or parsed.fragment:
        raise AppError(400, "UNSAFE_BASE_URL", "X-LLM-Base-URL 禁止包含查询参数 (?...) 或锚点片段 (#...)")

    # Direct IP literal check
    try:
        if _is_forbidden_ip(hostname):
            raise AppError(400, "UNSAFE_BASE_URL", "禁止将 X-LLM-Base-URL 指向内网、回环或云元数据 IP")
        return cleaned, [hostname]
    except ValueError:
        pass

    # DNS resolution check (blocks DNS rebinding/alias to private/metadata IPs)
    port = parsed.port or 443
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        raise AppError(400, "UNSAFE_BASE_URL", f"无法解析 X-LLM-Base-URL 主机名: {hostname}")

    if not infos:
        raise AppError(400, "UNSAFE_BASE_URL", "无法解析 X-LLM-Base-URL 目标地址")

    verified_ips: List[str] = []
    for info in infos:
        resolved_ip = info[4][0]
        try:
            if _is_forbidden_ip(resolved_ip):
                raise AppError(400, "UNSAFE_BASE_URL", "X-LLM-Base-URL 解析到受限内网或链路本地地址，已拦截")
        except ValueError:
            raise AppError(400, "UNSAFE_BASE_URL", "X-LLM-Base-URL 解析结果非法")
        if resolved_ip not in verified_ips:
            verified_ips.append(resolved_ip)
    return cleaned, verified_ips


def validate_safe_external_url(url: str) -> str:
    """Strictly validate BYOK base_url against SSRF (HTTPS only, public routable hosts only)."""
    cleaned, _ = resolve_and_validate_external_url(url)
    return cleaned


def extract_byok_config(request: Request) -> Dict[str, Any]:
    """Read ephemeral BYOK overrides synchronously (compatibility helper).

    SECURITY: Never allow X-LLM-Base-URL without X-LLM-API-Key (prevents exfiltrating server LLM_API_KEY).
    """
    api_key = (request.headers.get("X-LLM-API-Key") or "").strip()
    base_url = (request.headers.get("X-LLM-Base-URL") or "").strip().rstrip("/")
    model = (request.headers.get("X-LLM-Model") or "").strip()

    if base_url and not api_key:
        raise AppError(
            400,
            "INVALID_BYOK_CONFIG",
            "安全拦截：仅在同时提供自定义 X-LLM-API-Key 时才允许覆盖 X-LLM-Base-URL（严禁向外部地址转发服务端密钥）",
        )
    resolved_ips: List[str] = []
    if base_url:
        base_url, resolved_ips = resolve_and_validate_external_url(base_url)

    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "resolved_ips": resolved_ips,
    }


async def extract_byok_config_async(request: Request) -> Dict[str, Any]:
    """Async BYOK extractor offloading blocking DNS SSRF checks to a worker thread and pinning resolved IPs."""
    api_key = (request.headers.get("X-LLM-API-Key") or "").strip()
    base_url = (request.headers.get("X-LLM-Base-URL") or "").strip().rstrip("/")
    model = (request.headers.get("X-LLM-Model") or "").strip()

    if base_url and not api_key:
        raise AppError(
            400,
            "INVALID_BYOK_CONFIG",
            "安全拦截：仅在同时提供自定义 X-LLM-API-Key 时才允许覆盖 X-LLM-Base-URL（严禁向外部地址转发服务端密钥）",
        )
    resolved_ips: List[str] = []
    if base_url:
        base_url, resolved_ips = await asyncio.to_thread(resolve_and_validate_external_url, base_url)

    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "resolved_ips": resolved_ips,
    }


def write_audit(
    db: Session,
    request: Optional[Request],
    user: Optional[User],
    action: str,
    resource_type: str = "",
    resource_id: str = "",
    detail: Optional[dict] = None,
    status_code: int = 200,
):
    rid = get_request_id(request) if request else ""
    safe_detail = redact_sensitive(json.dumps(detail or {}, ensure_ascii=False))
    log = AuditLog(
        request_id=rid,
        user_id=user.id if user else None,
        username=user.username if user else "anonymous",
        role=user.role if user else "-",
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        detail_json=safe_detail,
        status_code=status_code,
    )
    db.add(log)
    db.commit()
