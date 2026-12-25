import json
from collections import defaultdict
from typing import Optional
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import get_current_user, resolve_project_id, write_audit
from app.database import get_db
from app.exceptions import AppError
from app.models import AuditLog, LlmCall, User

router = APIRouter(prefix="/api", tags=["Billing & Audit"])


@router.get("/billing/calls")
def list_billing_calls(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(LlmCall).filter(LlmCall.project_id == pid)
    if user.role != "B":
        q = q.filter(LlmCall.user_id == user.id)
    rows = q.order_by(LlmCall.id.desc()).limit(200).all()

    user_ids = {r.user_id for r in rows if r.user_id is not None}
    user_map = (
        dict(db.query(User.id, User.username).filter(User.id.in_(user_ids)).all())
        if user_ids
        else {}
    )
    return {
        "scope": "global" if user.role == "B" else "self",
        "project_id": pid,
        "quota_usd": user.quota_usd,
        "items": [
            {
                "id": r.id,
                "project_id": r.project_id,
                "user_id": r.user_id,
                "username": user_map.get(r.user_id, f"user#{r.user_id}"),
                "provider": r.provider,
                "model": r.model,
                "purpose": r.purpose,
                "prompt_tokens": r.prompt_tokens,
                "completion_tokens": r.completion_tokens,
                "total_tokens": r.total_tokens,
                "cost_usd": r.cost_usd,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }


@router.get("/billing/summary")
def billing_summary(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(LlmCall).filter(LlmCall.project_id == pid)
    if user.role != "B":
        q = q.filter(LlmCall.user_id == user.id)
    rows = q.all()

    by_model = defaultdict(
        lambda: {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost_usd": 0.0}
    )
    total_tokens = 0
    total_cost = 0.0
    for r in rows:
        k = (r.provider, r.model)
        by_model[k]["calls"] += 1
        by_model[k]["prompt_tokens"] += r.prompt_tokens
        by_model[k]["completion_tokens"] += r.completion_tokens
        by_model[k]["total_tokens"] += r.total_tokens
        by_model[k]["cost_usd"] = round(by_model[k]["cost_usd"] + r.cost_usd, 6)
        total_tokens += r.total_tokens
        total_cost = round(total_cost + r.cost_usd, 6)

    user_total_spent = float(
        db.query(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
        .filter(LlmCall.user_id == user.id)
        .scalar()
        or 0.0
    )

    breakdown = [{"provider": prov, "model": mod, **vals} for (prov, mod), vals in by_model.items()]
    return {
        "scope": "global" if user.role == "B" else "self",
        "project_id": pid,
        "total_calls": len(rows),
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
        "user_total_spent_usd": round(user_total_spent, 6),
        "user_quota_usd": user.quota_usd,
        "by_provider_model": breakdown,
    }


@router.get("/billing/chart")
def billing_chart(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(LlmCall).filter(LlmCall.project_id == pid)
    if user.role != "B":
        q = q.filter(LlmCall.user_id == user.id)
    rows = q.order_by(LlmCall.id.asc()).all()

    labels = []
    tokens_series = []
    cost_series = []
    by_pm = defaultdict(lambda: {"tokens": 0, "cost_usd": 0.0})

    for idx, r in enumerate(rows, 1):
        ts = r.created_at.strftime("%H:%M:%S") if r.created_at else f"#{idx}"
        labels.append(f"#{r.id} {ts}")
        tokens_series.append(r.total_tokens)
        cost_series.append(round(r.cost_usd, 6))
        key = f"{r.provider}/{r.model}"
        by_pm[key]["tokens"] += r.total_tokens
        by_pm[key]["cost_usd"] = round(by_pm[key]["cost_usd"] + r.cost_usd, 6)

    return {
        "scope": "global" if user.role == "B" else "self",
        "project_id": pid,
        "timeline": {
            "labels": labels,
            "tokens": tokens_series,
            "cost_usd": cost_series,
        },
        "by_model": {
            "labels": list(by_pm.keys()),
            "tokens": [v["tokens"] for v in by_pm.values()],
            "cost_usd": [v["cost_usd"] for v in by_pm.values()],
        },
    }


@router.get("/audit-logs")
def list_audit_logs(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    action: Optional[str] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role != "B":
        write_audit(db, request, user, "audit_read_denied", "audit", "", {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：仅管理员 (B) 可查看全局审计日志")

    q = db.query(AuditLog)
    if action:
        q = q.filter(AuditLog.action == action)
    rows = q.order_by(AuditLog.id.desc()).limit(limit).all()
    return {
        "items": [
            {
                "id": r.id,
                "request_id": r.request_id,
                "user_id": r.user_id,
                "username": r.username,
                "role": r.role,
                "action": r.action,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "detail": json.loads(r.detail_json or "{}"),
                "status_code": r.status_code,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }
