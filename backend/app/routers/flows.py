import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth import (
    assert_project_scope,
    get_current_user,
    resolve_project_id,
    write_audit,
)
from app.database import get_db
from app.exceptions import AppError
from app.models import Device, Flowchart, FlowchartVersion, QuestionnaireAnswer, User
from app.services.flow_service import (
    build_draft_flow_from_answers,
    compute_snapshot_hash,
    nodes_edges_to_mermaid,
)

router = APIRouter(prefix="/api/flows", tags=["Flowchart & Confirmation Gate"])


class CreateFlowRequest(BaseModel):
    project_id: Optional[int] = None
    device_id: int = 1
    answer_id: Optional[int] = None
    name: str = "工业温控 PLC 控制流程图"
    answers: Optional[Dict[str, Any]] = None


class SaveLayoutRequest(BaseModel):
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]]
    name: Optional[str] = None


class BulkEditRequest(BaseModel):
    node_ids: List[str]
    updates: Dict[str, Any]


def serialize_flow(f: Flowchart) -> dict:
    return {
        "id": f.id,
        "project_id": f.project_id,
        "owner_id": f.owner_id,
        "device_id": f.device_id,
        "answer_id": f.answer_id,
        "name": f.name,
        "status": f.status,
        "version": f.version,
        "nodes": json.loads(f.nodes_json),
        "edges": json.loads(f.edges_json),
        "mermaid": f.mermaid_text,
        "confirmed_by": f.confirmed_by,
        "confirmed_at": f.confirmed_at.isoformat() if f.confirmed_at else None,
        "snapshot_hash": f.snapshot_hash,
        "updated_at": f.updated_at.isoformat() if f.updated_at else None,
    }


def _check_flow_access(db: Session, flow: Flowchart, user: User, pid: int):
    assert_project_scope(db, user, flow.project_id, pid)
    if user.role != "B" and flow.owner_id != user.id:
        raise AppError(403, "FORBIDDEN", "无权访问其他用户的流程图")


@router.get("")
def list_flows(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(Flowchart).filter(Flowchart.project_id == pid)
    if user.role != "B":
        q = q.filter(Flowchart.owner_id == user.id)
    rows = q.order_by(Flowchart.updated_at.desc()).all()
    return {"items": [serialize_flow(r) for r in rows]}


@router.post("")
def create_flow(
    body: CreateFlowRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)

    # Validate target device exists and belongs to current project (prevents cross-project binding)
    device = db.query(Device).filter(Device.id == body.device_id).first()
    if not device:
        raise AppError(404, "DEVICE_NOT_FOUND", "绑定的目标设备不存在")
    assert_project_scope(db, user, device.project_id, pid)

    answers = body.answers or {}
    if body.answer_id:
        ans = db.query(QuestionnaireAnswer).filter(QuestionnaireAnswer.id == body.answer_id).first()
        if not ans:
            raise AppError(404, "ANSWER_NOT_FOUND", "关联的问卷答案不存在")
        assert_project_scope(db, user, ans.project_id, pid)
        if user.role != "B" and ans.user_id != user.id:
            raise AppError(403, "FORBIDDEN", "无权引用其他用户的问卷答卷")
        answers = json.loads(ans.answers_json)

    nodes, edges, mermaid = build_draft_flow_from_answers(answers)
    flow = Flowchart(
        project_id=pid,
        owner_id=user.id,
        device_id=device.id,
        answer_id=body.answer_id,
        name=body.name,
        status="draft",
        version=1,
        nodes_json=json.dumps(nodes, ensure_ascii=False),
        edges_json=json.dumps(edges, ensure_ascii=False),
        mermaid_text=mermaid,
    )
    db.add(flow)
    db.commit()
    db.refresh(flow)

    db.add(
        FlowchartVersion(
            flow_id=flow.id,
            version=1,
            status="draft",
            nodes_json=flow.nodes_json,
            edges_json=flow.edges_json,
            mermaid_text=flow.mermaid_text,
            saved_by=user.id,
        )
    )
    db.commit()

    write_audit(db, request, user, "flow_create", "flowchart", str(flow.id), {"name": flow.name, "project_id": pid}, 200)
    return serialize_flow(flow)


@router.get("/{flow_id}")
def get_flow(
    flow_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    flow = db.query(Flowchart).filter(Flowchart.id == flow_id).first()
    if not flow:
        raise AppError(404, "FLOW_NOT_FOUND", "流程图不存在")
    _check_flow_access(db, flow, user, pid)
    return serialize_flow(flow)


@router.put("/{flow_id}/layout")
def save_flow_layout(
    flow_id: int,
    body: SaveLayoutRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request)
    flow = db.query(Flowchart).filter(Flowchart.id == flow_id).first()
    if not flow:
        raise AppError(404, "FLOW_NOT_FOUND", "流程图不存在")
    _check_flow_access(db, flow, user, pid)

    reverted = flow.status == "confirmed"
    flow.nodes_json = json.dumps(body.nodes, ensure_ascii=False)
    flow.edges_json = json.dumps(body.edges, ensure_ascii=False)
    flow.mermaid_text = nodes_edges_to_mermaid(body.nodes, body.edges)
    if body.name:
        flow.name = body.name
    flow.version += 1
    flow.status = "draft"
    flow.snapshot_hash = None
    flow.confirmed_by = None
    flow.confirmed_at = None
    flow.frozen_package_json = None

    db.add(
        FlowchartVersion(
            flow_id=flow.id,
            version=flow.version,
            status="draft",
            nodes_json=flow.nodes_json,
            edges_json=flow.edges_json,
            mermaid_text=flow.mermaid_text,
            saved_by=user.id,
        )
    )
    db.commit()
    db.refresh(flow)

    write_audit(
        db,
        request,
        user,
        "flow_save_layout",
        "flowchart",
        str(flow.id),
        {"version": flow.version, "reverted_to_draft": reverted},
        200,
    )
    out = serialize_flow(flow)
    out["reverted_to_draft"] = reverted
    return out


@router.post("/{flow_id}/bulk-edit")
def bulk_edit_nodes(
    flow_id: int,
    body: BulkEditRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request)
    flow = db.query(Flowchart).filter(Flowchart.id == flow_id).first()
    if not flow:
        raise AppError(404, "FLOW_NOT_FOUND", "流程图不存在")
    _check_flow_access(db, flow, user, pid)

    if not body.node_ids:
        raise AppError(400, "EMPTY_SELECTION", "请至少选中一个节点进行批量圈改")

    effective_updates = {k: v for k, v in (body.updates or {}).items() if v is not None and v != ""}
    if not effective_updates:
        raise AppError(400, "EMPTY_UPDATES", "批量圈改缺少有效更新字段，操作已取消")

    nodes = json.loads(flow.nodes_json)
    edges = json.loads(flow.edges_json)
    target_set = set(body.node_ids)
    updated_count = 0

    for n in nodes:
        if n.get("id") in target_set:
            data = n.setdefault("data", {})
            for k, v in effective_updates.items():
                if k == "label":
                    n["label"] = v
                else:
                    data[k] = v
            updated_count += 1

    if updated_count == 0:
        raise AppError(400, "NO_MATCHING_NODES", "未命中任何有效节点 ID，操作已取消")

    reverted = flow.status == "confirmed"
    flow.nodes_json = json.dumps(nodes, ensure_ascii=False)
    flow.mermaid_text = nodes_edges_to_mermaid(nodes, edges)
    flow.version += 1
    flow.status = "draft"
    flow.snapshot_hash = None
    flow.confirmed_by = None
    flow.confirmed_at = None
    flow.frozen_package_json = None

    db.add(
        FlowchartVersion(
            flow_id=flow.id,
            version=flow.version,
            status="draft",
            nodes_json=flow.nodes_json,
            edges_json=flow.edges_json,
            mermaid_text=flow.mermaid_text,
            saved_by=user.id,
        )
    )
    db.commit()
    db.refresh(flow)

    write_audit(
        db,
        request,
        user,
        "flow_bulk_edit",
        "flowchart",
        str(flow.id),
        {"node_ids": body.node_ids, "updated_count": updated_count, "reverted_to_draft": reverted},
        200,
    )
    out = serialize_flow(flow)
    out["updated_count"] = updated_count
    out["reverted_to_draft"] = reverted
    return out


@router.post("/{flow_id}/confirm")
def confirm_flow(
    flow_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request)
    flow = db.query(Flowchart).filter(Flowchart.id == flow_id).first()
    if not flow:
        raise AppError(404, "FLOW_NOT_FOUND", "流程图不存在")
    _check_flow_access(db, flow, user, pid)

    answers = {}
    if flow.answer_id:
        ans = db.query(QuestionnaireAnswer).filter(QuestionnaireAnswer.id == flow.answer_id).first()
        if ans:
            answers = json.loads(ans.answers_json)

    nodes = json.loads(flow.nodes_json)
    edges = json.loads(flow.edges_json)
    now = datetime.now(timezone.utc)

    hash_input = {
        "flow_id": flow.id,
        "flow_version": flow.version,
        "answers": answers,
        "nodes": nodes,
        "edges": edges,
    }
    snap_hash = compute_snapshot_hash(hash_input)
    frozen_package = {
        "flow_id": flow.id,
        "flow_version": flow.version,
        "status": "confirmed",
        "answers": answers,
        "nodes": nodes,
        "edges": edges,
        "mermaid": flow.mermaid_text,
        "confirmed_by": user.username,
        "confirmed_at": now.isoformat(),
        "snapshot_hash": snap_hash,
    }

    flow.status = "confirmed"
    flow.confirmed_by = user.username
    flow.confirmed_at = now
    flow.snapshot_hash = snap_hash
    flow.frozen_package_json = json.dumps(frozen_package, ensure_ascii=False)

    db.add(
        FlowchartVersion(
            flow_id=flow.id,
            version=flow.version,
            status="confirmed",
            nodes_json=flow.nodes_json,
            edges_json=flow.edges_json,
            mermaid_text=flow.mermaid_text,
            snapshot_hash=snap_hash,
            saved_by=user.id,
        )
    )
    db.commit()
    db.refresh(flow)

    write_audit(
        db,
        request,
        user,
        "flow_confirm",
        "flowchart",
        str(flow.id),
        {"version": flow.version, "snapshot_hash": snap_hash},
        200,
    )
    return {"flow": serialize_flow(flow), "snapshot": frozen_package}


@router.get("/{flow_id}/snapshot")
def get_flow_snapshot(
    flow_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    flow = db.query(Flowchart).filter(Flowchart.id == flow_id).first()
    if not flow:
        raise AppError(404, "FLOW_NOT_FOUND", "流程图不存在")
    _check_flow_access(db, flow, user, pid)
    if flow.status != "confirmed" or not flow.frozen_package_json:
        raise AppError(409, "FLOW_NOT_CONFIRMED", "流程图尚未确认锁定，无冻结需求包快照")
    return json.loads(flow.frozen_package_json)
