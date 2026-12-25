import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import config
from app.auth import (
    assert_project_scope,
    enforce_rate_limit,
    extract_byok_config_async,
    get_current_user,
    resolve_project_id,
    write_audit,
)
from app.database import get_db
from app.exceptions import AppError
from app.models import (
    AgentMemory,
    ChatMessage,
    ChatSession,
    CodeArtifact,
    Device,
    DeviceCapability,
    Flowchart,
    FlowchartVersion,
    User,
)
from app.services.llm_service import (
    generate_micropython_template,
    invoke_llm,
    list_public_providers,
    parse_structured_llm_json,
    validate_micropython_code,
)
from app.services.rag_service import search_rag_docs
from app.services.review_service import review_micropython_artifact

router = APIRouter(prefix="/api", tags=["Agent, Multi-turn Chat, LLM & Code Review"])

MAX_HISTORY_MESSAGES = 16  # 8 multi-turn rounds


class CreateSessionRequest(BaseModel):
    project_id: Optional[int] = None
    device_id: int = 1
    title: str = Field(default="新工程对话", max_length=200)


class AgentChatRequest(BaseModel):
    project_id: Optional[int] = None
    device_id: int = 1
    session_id: Optional[int] = None
    message: str = Field(..., min_length=1)
    provider: Optional[str] = None
    model: Optional[str] = None
    rag_scope: Optional[str] = None
    allow_fallback: bool = False


class GenerateCodeRequest(BaseModel):
    project_id: Optional[int] = None
    flow_id: int
    snapshot_hash: str
    device_id: int = 1
    capability_version: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    allow_fallback: bool = False


class ReviewDecisionRequest(BaseModel):
    comment: str = ""


class ReReviewRequest(BaseModel):
    provider: Optional[str] = None
    model: Optional[str] = None


def serialize_artifact(r: CodeArtifact) -> dict:
    return {
        "id": r.id,
        "project_id": r.project_id,
        "flow_id": r.flow_id,
        "flow_version": r.flow_version,
        "snapshot_hash": r.snapshot_hash,
        "device_id": r.device_id,
        "capability_version": r.capability_version,
        "provider": r.provider,
        "model": r.model,
        "main_py": r.main_py,
        "config": json.loads(r.config_json),
        "io_binding": json.loads(r.io_binding_json),
        "validation_report": json.loads(r.validation_report_json),
        "design_notes": r.design_notes,
        "review_status": r.review_status,
        "ai_review_report": json.loads(r.ai_review_report_json or "{}"),
        "review_comment": r.review_comment,
        "reviewed_by": r.reviewed_by,
        "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
        "created_by": r.created_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def _build_dynamic_flow_rag_query(frozen_pkg: Dict[str, Any]) -> str:
    """Build RAG query dynamically from frozen flowchart nodes, peripherals, pins, and control target."""
    parts: List[str] = []
    answers = frozen_pkg.get("answers") or {}
    if answers.get("control_target"):
        parts.append(str(answers["control_target"]))
    if answers.get("board_type"):
        parts.append(str(answers["board_type"]))
    if answers.get("exception_policy"):
        parts.append(str(answers["exception_policy"]))
    for n in frozen_pkg.get("nodes") or []:
        if n.get("label"):
            parts.append(str(n["label"]))
        d = n.get("data") or {}
        for k in ("peripheral", "pin", "control_target"):
            if d.get(k):
                parts.append(str(d[k]))
    query = " ".join(parts).strip()
    return query[:300] or "MicroPython PLC GPIO 安全约束"


@router.get("/llm/providers")
def get_llm_providers(user: User = Depends(get_current_user)):
    return {"items": list_public_providers()}


@router.get("/agent/sessions")
def list_chat_sessions(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(ChatSession).filter(ChatSession.project_id == pid)
    if user.role != "B":
        q = q.filter(ChatSession.user_id == user.id)
    rows = q.order_by(ChatSession.updated_at.desc(), ChatSession.id.desc()).limit(50).all()
    return {
        "items": [
            {
                "id": s.id,
                "project_id": s.project_id,
                "device_id": s.device_id,
                "user_id": s.user_id,
                "title": s.title,
                "created_at": s.created_at.isoformat() if s.created_at else None,
                "updated_at": s.updated_at.isoformat() if s.updated_at else None,
            }
            for s in rows
        ]
    }


@router.post("/agent/sessions")
def create_chat_session(
    body: CreateSessionRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)
    device = db.query(Device).filter(Device.id == body.device_id, Device.project_id == pid).first()
    sess = ChatSession(
        project_id=pid,
        device_id=device.id if device else None,
        user_id=user.id,
        title=body.title.strip() or "新工程对话",
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return {
        "id": sess.id,
        "project_id": sess.project_id,
        "device_id": sess.device_id,
        "user_id": sess.user_id,
        "title": sess.title,
        "created_at": sess.created_at.isoformat() if sess.created_at else None,
    }


@router.get("/agent/sessions/{session_id}/messages")
def get_session_messages(
    session_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    sess = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if not sess:
        raise AppError(404, "SESSION_NOT_FOUND", "对话会话不存在")
    assert_project_scope(db, user, sess.project_id, pid)
    if user.role != "B" and sess.user_id != user.id:
        raise AppError(403, "FORBIDDEN", "无权查看其他用户的会话历史")

    msgs = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == sess.id)
        .order_by(ChatMessage.id.asc())
        .all()
    )
    return {
        "session_id": sess.id,
        "title": sess.title,
        "items": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "citations": json.loads(m.citations_json or "[]"),
                "provider": m.provider,
                "model": m.model,
                "execution_mode": m.execution_mode,
                "usage": json.loads(m.usage_json or "{}"),
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ],
    }


@router.delete("/agent/sessions/{session_id}")
def delete_chat_session(
    session_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    sess = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if not sess:
        raise AppError(404, "SESSION_NOT_FOUND", "对话会话不存在")
    assert_project_scope(db, user, sess.project_id, pid)
    if user.role != "B" and sess.user_id != user.id:
        raise AppError(403, "FORBIDDEN", "无权删除其他用户的对话会话")
    db.delete(sess)
    db.commit()
    return {"deleted": True, "session_id": session_id}


@router.post("/agent/chat")
async def agent_chat(
    body: AgentChatRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    enforce_rate_limit(request, bucket="llm_chat")
    pid = resolve_project_id(db, user, request, body.project_id)
    byok = await extract_byok_config_async(request)

    device = db.query(Device).filter(Device.id == body.device_id, Device.project_id == pid).first()
    board = device.board if device else None
    firmware = device.firmware_version if device else None

    # Resolve or create persistent multi-turn ChatSession
    sess: Optional[ChatSession] = None
    if body.session_id is not None:
        sess = db.query(ChatSession).filter(ChatSession.id == body.session_id).first()
        if not sess:
            raise AppError(404, "SESSION_NOT_FOUND", "对话会话不存在")
        assert_project_scope(db, user, sess.project_id, pid)
        if user.role != "B" and sess.user_id != user.id:
            raise AppError(403, "FORBIDDEN", "无权向其他用户的对话会话发送消息")
    else:
        sess = ChatSession(
            project_id=pid,
            device_id=device.id if device else None,
            user_id=user.id,
            title=body.message[:40],
        )
        db.add(sess)
        db.commit()
        db.refresh(sess)

    # Load previous turns from ChatMessage for real multi-turn context
    prev_msgs = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == sess.id)
        .order_by(ChatMessage.id.desc())
        .limit(MAX_HISTORY_MESSAGES)
        .all()
    )
    prev_msgs = list(reversed(prev_msgs))

    # Hybrid RAG retrieval (permission-filtered BEFORE scoring)
    rag_hits = search_rag_docs(
        db=db,
        user=user,
        query=body.message,
        scope=body.rag_scope,
        board=board,
        firmware=firmware,
        project_id=pid,
        limit=5,
    )
    if not rag_hits:
        rag_hits = search_rag_docs(db=db, user=user, query="", scope=body.rag_scope, project_id=pid, limit=3)

    mem_q = db.query(AgentMemory).filter(AgentMemory.project_id == pid)
    if user.role != "B":
        mem_q = mem_q.filter((AgentMemory.scope == "public") | (AgentMemory.owner_id == user.id))
    memories = mem_q.order_by(AgentMemory.id.desc()).limit(3).all()

    citations = [
        {
            "id": h["id"],
            "title": h["title"],
            "scope": h["scope"],
            "version": h["version"],
            "tags": h["industry_tags"],
            "snippet": h["snippet"],
            "relevance": h.get("relevance", "medium"),
            "retrieval_mode": h.get("retrieval_mode", "hybrid_rrf"),
        }
        for h in rag_hits
    ]

    ref_text = "\n".join(
        [f"- [{c['scope']}] {c['title']} ({c['version']}): {c['snippet']}" for c in citations]
    ) or "无匹配知识库片段"
    mem_text = "\n".join([f"- {m.summary}" for m in memories]) or "无历史记忆"

    system_prompt = (
        "你是 OpenPLC-AI-Studio MicroPython 硬件编程助手。仅基于设备能力模型、历史上下文与 RAG 约束给出工程建议，"
        "严禁生成底层 C 固件、分区表、引导程序或直接寄存器访问代码。\n"
        f"当前设备: {device.device_uid if device else 'N/A'} (board={board}, fw={firmware})\n"
        f"检索到的知识库引用:\n{ref_text}\n"
        f"长期工程记忆:\n{mem_text}"
    )

    llm_messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for pm in prev_msgs:
        llm_messages.append({"role": pm.role, "content": pm.content})
    llm_messages.append({"role": "user", "content": body.message})

    prev_context_note = f"（已承接本会话前 {len(prev_msgs) // 2} 轮对话上下文）" if prev_msgs else ""
    mock_reply = (
        f"已结合设备 **{device.device_uid if device else 'AI-PLC'}** ({board} / {firmware}) 能力快照、"
        f"{len(citations)} 条混合 RAG 引用{prev_context_note}为您分析：\n\n"
        f"1. **需求理解**：针对「{body.message}」，建议使用 MicroPython 白名单接口 (`machine.Pin/ADC/PWM`) 实现，严格遵守硬件引脚白名单。\n"
        f"2. **安全约束**：急停输入 `GPIO4` 须高优先级监测，异常或急停触发后立即断开输出继电器并写入脱敏运行日志。\n"
        f"3. **工程闭环**：在「问卷与流程图」确认锁定后生成代码，经「AST + AI 安全评审」与管理员审批后即可打包下发。"
    )

    try:
        reply_text, call, mode = await invoke_llm(
            db=db,
            project_id=pid,
            user=user,
            provider=body.provider,
            model=body.model,
            purpose="agent_chat",
            system_prompt=system_prompt,
            user_prompt=body.message,
            mock_response=mock_reply,
            messages=llm_messages,
            byok=byok,
            allow_fallback=body.allow_fallback,
        )
    except AppError as e:
        if e.status_code == 429:
            write_audit(db, request, user, "quota_rejected", "llm", body.provider or "default", {"purpose": "agent_chat"}, 429)
        raise

    usage_dict = {
        "prompt_tokens": call.prompt_tokens,
        "completion_tokens": call.completion_tokens,
        "total_tokens": call.total_tokens,
        "cost_usd": call.cost_usd,
    }

    # Persist user turn and assistant turn into ChatMessage
    db.add(ChatMessage(session_id=sess.id, role="user", content=body.message))
    db.add(
        ChatMessage(
            session_id=sess.id,
            role="assistant",
            content=reply_text,
            citations_json=json.dumps(citations, ensure_ascii=False),
            provider=call.provider,
            model=call.model,
            execution_mode=mode,
            usage_json=json.dumps(usage_dict, ensure_ascii=False),
        )
    )
    sess.updated_at = datetime.now(timezone.utc)

    mem = AgentMemory(
        project_id=pid,
        scope="private",
        owner_id=user.id,
        summary=f"[会话#{sess.id}] 用户询问「{body.message[:60]}」，引用 {len(citations)} 篇知识库文档。",
        source_refs_json=json.dumps([c["id"] for c in citations]),
    )
    db.add(mem)
    db.commit()

    write_audit(
        db,
        request,
        user,
        "llm_chat",
        "llm_call",
        str(call.id),
        {"project_id": pid, "session_id": sess.id, "provider": call.provider, "model": call.model, "mode": mode, "tokens": call.total_tokens},
        200,
    )
    return {
        "session_id": sess.id,
        "history_turns_used": len(prev_msgs) // 2,
        "reply": reply_text,
        "provider": call.provider,
        "model": call.model,
        "execution_mode": mode,
        "citations": citations,
        "tools_used": ["device_capability_query", "hybrid_rag_search", "multi_turn_memory"],
        "usage": usage_dict,
    }


@router.get("/agent/memories")
def list_memories(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(AgentMemory).filter(AgentMemory.project_id == pid)
    if user.role != "B":
        q = q.filter((AgentMemory.scope == "public") | (AgentMemory.owner_id == user.id))
    rows = q.order_by(AgentMemory.id.desc()).limit(20).all()
    return {
        "items": [
            {
                "id": r.id,
                "scope": r.scope,
                "owner_id": r.owner_id,
                "summary": r.summary,
                "source_refs": json.loads(r.source_refs_json or "[]"),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


@router.post("/code/generate")
async def generate_code(
    body: GenerateCodeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    enforce_rate_limit(request, bucket="code_generate")
    if not user.can_generate:
        write_audit(db, request, user, "code_generate_denied", "flowchart", str(body.flow_id), {}, 403)
        raise AppError(403, "FORBIDDEN", "当前账号没有代码生成权限")

    pid = resolve_project_id(db, user, request, body.project_id)
    flow = db.query(Flowchart).filter(Flowchart.id == body.flow_id).first()
    if not flow:
        raise AppError(404, "FLOW_NOT_FOUND", "流程图不存在")
    assert_project_scope(db, user, flow.project_id, pid)
    if user.role != "B" and flow.owner_id != user.id:
        raise AppError(403, "FORBIDDEN", "无权为其他用户的流程图生成代码")

    if flow.status != "confirmed" or not flow.snapshot_hash or not flow.frozen_package_json:
        write_audit(db, request, user, "code_generate_blocked_unconfirmed", "flowchart", str(flow.id), {"status": flow.status}, 409)
        raise AppError(
            409,
            "FLOW_NOT_CONFIRMED",
            "门禁拦截 (409)：流程图尚未确认锁定或修改后已回退为 draft，必须重新确认锁定后才能生成代码",
            details={"flow_id": flow.id, "current_status": flow.status, "current_version": flow.version},
        )

    if body.snapshot_hash != flow.snapshot_hash:
        write_audit(
            db,
            request,
            user,
            "code_generate_blocked_hash_mismatch",
            "flowchart",
            str(flow.id),
            {"expected": flow.snapshot_hash, "got": body.snapshot_hash},
            409,
        )
        raise AppError(
            409,
            "SNAPSHOT_HASH_MISMATCH",
            "门禁拦截 (409)：流程图 snapshot_hash 不匹配（可能已被修改），请重新确认流程图后再生成代码",
            details={"expected_hash": flow.snapshot_hash, "received_hash": body.snapshot_hash},
        )

    device = db.query(Device).filter(Device.id == body.device_id).first()
    if not device:
        raise AppError(404, "DEVICE_NOT_FOUND", "目标设备不存在")
    assert_project_scope(db, user, device.project_id, pid)

    cap_rec = (
        db.query(DeviceCapability)
        .filter(DeviceCapability.device_id == device.id)
        .order_by(DeviceCapability.id.desc())
        .first()
    )
    if not cap_rec:
        raise AppError(409, "CAPABILITY_MISSING", "设备尚未上报能力快照，请先查询并上报设备能力")
    if body.capability_version and body.capability_version != cap_rec.capability_version:
        raise AppError(
            409,
            "CAPABILITY_VERSION_MISMATCH",
            f"能力版本不匹配：请求 {body.capability_version} != 缓存 {cap_rec.capability_version}，请重新查询设备能力",
        )

    byok = await extract_byok_config_async(request)
    frozen_pkg = json.loads(flow.frozen_package_json)
    capability = json.loads(cap_rec.payload_json)

    # Dynamic RAG query derived from frozen flowchart semantics
    dynamic_query = _build_dynamic_flow_rag_query(frozen_pkg)
    rag_refs = search_rag_docs(
        db=db,
        user=user,
        query=dynamic_query,
        board=device.board,
        firmware=device.firmware_version,
        project_id=pid,
        limit=4,
    )

    tpl_main_py, tpl_config, tpl_binding = generate_micropython_template(frozen_pkg, capability, rag_refs)
    mock_structured = json.dumps(
        {
            "main_py": tpl_main_py,
            "config": tpl_config,
            "io_binding": tpl_binding,
            "design_notes": f"基于冻结流程图 v{flow.version} 与混合 RAG ({len(rag_refs)} 条引用) 生成，待评审确认。",
        },
        ensure_ascii=False,
    )

    rag_ctx = "\n".join([f"- {r['title']} ({r['version']}): {r['snippet']}" for r in rag_refs]) or "无"
    system_prompt = (
        "你是工业 MicroPython PLC 代码生成引擎。请严格输出一个合法 JSON 对象，字段如下：\n"
        '{"main_py": "完整 MicroPython 代码", "config": {运行时配置对象}, '
        '"io_binding": {"board": "...", "capability_version": "...", "bindings": [{"name": "...", "pin": "GPIOx", "mode": "...", "group": "..."}]}, '
        '"design_notes": "控制逻辑与安全联锁说明"}\n'
        f"硬性约束：仅允许导入 {sorted(['machine', 'time', 'utime', 'json', 'ujson', 'math', 'plc_sdk'])}；"
        f"仅允许使用白名单 API: {', '.join(config.PYTHON_API_WHITELIST)}；"
        "严禁使用未在设备能力快照中声明的 GPIO 引脚；严禁访问底层寄存器、文件系统写入或执行任意代码。"
    )
    user_prompt = (
        f"冻结需求包: {json.dumps(frozen_pkg, ensure_ascii=False)[:2200]}\n"
        f"设备能力快照: {json.dumps(capability, ensure_ascii=False)[:1400]}\n"
        f"相关知识库约束:\n{rag_ctx}"
    )

    real_key = config.get_default_real_provider_key()
    is_real_provider = (body.provider is None) or (
        body.provider in config.LLM_PROVIDERS and config.LLM_PROVIDERS[body.provider].get("type") == "openai_compatible"
    )
    use_real_mode = bool(byok.get("api_key")) or (
        is_real_provider and bool(config.get_provider_api_key(body.provider or real_key))
    )

    try:
        raw_out, call, mode = await invoke_llm(
            db=db,
            project_id=pid,
            user=user,
            provider=body.provider,
            model=body.model,
            purpose="code_generate",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mock_response=mock_structured,
            byok=byok,
            json_mode=True,
            allow_fallback=body.allow_fallback,
        )
    except AppError as e:
        if e.status_code == 429:
            write_audit(db, request, user, "quota_rejected", "llm", body.provider or "default", {"purpose": "code_generate"}, 429)
        raise

    def _unpack_generation(text_resp: str) -> tuple[str, Dict[str, Any], Dict[str, Any], str]:
        parsed = parse_structured_llm_json(text_resp)
        if parsed and isinstance(parsed.get("main_py"), str) and parsed["main_py"].strip():
            cfg_out = parsed.get("config") if isinstance(parsed.get("config"), dict) else tpl_config
            io_out = parsed.get("io_binding") if isinstance(parsed.get("io_binding"), dict) else tpl_binding
            notes_out = str(parsed.get("design_notes") or f"由 {call.provider}/{call.model} 结构化生成")
            return parsed["main_py"].strip(), cfg_out, io_out, notes_out
        # Raw python code fallback extraction if model returned fenced python instead of JSON
        code_txt = text_resp.strip()
        if "```python" in code_txt:
            code_txt = code_txt.split("```python", 1)[1].split("```", 1)[0].strip()
        elif "```" in code_txt:
            code_txt = code_txt.split("```", 1)[1].split("```", 1)[0].strip()
        return code_txt, tpl_config, tpl_binding, f"由 {call.provider}/{call.model} 生成"

    final_code, config_obj, io_binding, design_notes = _unpack_generation(raw_out)
    report = validate_micropython_code(final_code, io_binding, capability)
    calls_used = [call]

    # Bounded 1-shot auto-repair retry when real LLM fails strict AST / Pin validation
    if not report["passed"] and use_real_mode and mode in ("real_api", "byok_real_api"):
        repair_prompt = (
            f"你刚才生成的 MicroPython 代码未通过 AST 与引脚白名单静态安全校验，错误列表如下：\n"
            f"{json.dumps(report['errors'], ensure_ascii=False)}\n"
            "请严格修复所有错误，并重新输出完整的合法 JSON 对象（包含 main_py, config, io_binding, design_notes）。"
        )
        repaired_out, call_repair, _ = await invoke_llm(
            db=db,
            project_id=pid,
            user=user,
            provider=body.provider,
            model=body.model,
            purpose="code_generate_repair",
            system_prompt=system_prompt,
            user_prompt=repair_prompt,
            mock_response=mock_structured,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
                {"role": "assistant", "content": raw_out[:3000]},
                {"role": "user", "content": repair_prompt},
            ],
            byok=byok,
            json_mode=True,
            allow_fallback=False,
        )
        calls_used.append(call_repair)
        call = call_repair
        final_code, config_obj, io_binding, design_notes = _unpack_generation(repaired_out)
        report = validate_micropython_code(final_code, io_binding, capability)

    if not report["passed"]:
        raise AppError(422, "STATIC_VALIDATION_FAILED", "生成代码未通过严格 AST 安全与引脚白名单校验", details=report)

    # Run AI + deterministic AST review automatically before persisting pending_review artifact
    ai_review_report = await review_micropython_artifact(
        db=db,
        project_id=pid,
        user=user,
        main_py=final_code,
        validation_report=report,
        frozen_package=frozen_pkg,
        provider=body.provider,
        model=body.model,
        byok=byok,
    )

    artifact = CodeArtifact(
        project_id=pid,
        flow_id=flow.id,
        flow_version=flow.version,
        snapshot_hash=flow.snapshot_hash,
        device_id=device.id,
        capability_version=cap_rec.capability_version,
        provider=call.provider,
        model=call.model,
        main_py=final_code,
        config_json=json.dumps(config_obj, ensure_ascii=False, indent=2),
        io_binding_json=json.dumps(io_binding, ensure_ascii=False, indent=2),
        validation_report_json=json.dumps(report, ensure_ascii=False, indent=2),
        design_notes=design_notes,
        review_status="pending_review",
        ai_review_report_json=json.dumps(ai_review_report, ensure_ascii=False, indent=2),
        created_by=user.id,
    )
    db.add(artifact)
    db.commit()
    db.refresh(artifact)

    write_audit(
        db,
        request,
        user,
        "code_generate",
        "code_artifact",
        str(artifact.id),
        {
            "project_id": pid,
            "flow_id": flow.id,
            "flow_version": flow.version,
            "snapshot_hash": flow.snapshot_hash,
            "provider": call.provider,
            "model": call.model,
            "review_score": ai_review_report.get("overall_score"),
            "review_status": artifact.review_status,
        },
        200,
    )
    out = serialize_artifact(artifact)
    out["execution_mode"] = mode
    out["usage"] = {
        "prompt_tokens": sum(c.prompt_tokens for c in calls_used),
        "completion_tokens": sum(c.completion_tokens for c in calls_used),
        "total_tokens": sum(c.total_tokens for c in calls_used),
        "cost_usd": round(sum(c.cost_usd for c in calls_used), 6),
    }
    return out


@router.post("/code/artifacts/{artifact_id}/review")
async def trigger_artifact_review(
    artifact_id: int,
    body: ReReviewRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    enforce_rate_limit(request, bucket="code_review")
    pid = resolve_project_id(db, user, request)
    art = db.query(CodeArtifact).filter(CodeArtifact.id == artifact_id).first()
    if not art:
        raise AppError(404, "ARTIFACT_NOT_FOUND", "代码产物不存在")
    assert_project_scope(db, user, art.project_id, pid)
    if user.role != "B" and art.created_by != user.id:
        raise AppError(403, "FORBIDDEN", "无权评审其他用户的代码产物")
    if art.review_status in ("approved", "rejected"):
        raise AppError(
            409,
            "ARTIFACT_REVIEW_LOCKED",
            f"门禁拦截 (409)：代码产物 #{art.id} 已处于终态 `{art.review_status}`，禁止重新评审覆盖审查报告",
            details={"artifact_id": art.id, "review_status": art.review_status},
        )

    byok = await extract_byok_config_async(request)
    fv = (
        db.query(FlowchartVersion)
        .filter(
            FlowchartVersion.flow_id == art.flow_id,
            FlowchartVersion.version == art.flow_version,
            FlowchartVersion.snapshot_hash == art.snapshot_hash,
        )
        .order_by(FlowchartVersion.id.desc())
        .first()
    )
    frozen_pkg = (
        {"nodes": json.loads(fv.nodes_json), "edges": json.loads(fv.edges_json)}
        if fv
        else {"nodes": [], "edges": []}
    )
    ai_review = await review_micropython_artifact(
        db=db,
        project_id=art.project_id,
        user=user,
        main_py=art.main_py,
        validation_report=json.loads(art.validation_report_json or "{}"),
        frozen_package=frozen_pkg,
        provider=body.provider,
        model=body.model,
        byok=byok,
    )
    art.ai_review_report_json = json.dumps(ai_review, ensure_ascii=False, indent=2)
    db.commit()
    db.refresh(art)
    write_audit(db, request, user, "code_artifact_ai_review", "code_artifact", str(art.id), {"score": ai_review["overall_score"]}, 200)
    return serialize_artifact(art)


@router.post("/code/artifacts/{artifact_id}/approve")
def approve_code_artifact(
    artifact_id: int,
    body: ReviewDecisionRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # HARD REVIEW RBAC: Only Admin/Reviewer (role B) can approve artifacts for release
    if user.role != "B":
        write_audit(db, request, user, "code_artifact_approve_denied", "code_artifact", str(artifact_id), {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：普通用户 (A) 禁止自审批准代码产物，必须由管理员 (B) 独立审查确认")

    pid = resolve_project_id(db, user, request)
    art = db.query(CodeArtifact).filter(CodeArtifact.id == artifact_id).first()
    if not art:
        raise AppError(404, "ARTIFACT_NOT_FOUND", "代码产物不存在")
    assert_project_scope(db, user, art.project_id, pid)

    if art.review_status == "rejected":
        raise AppError(
            409,
            "ARTIFACT_REJECTED",
            "已驳回的代码产物不可直接重新批准，请修改流程图或重新生成新产物后再审",
        )
    if art.review_status == "approved":
        return serialize_artifact(art)

    art.review_status = "approved"
    art.review_comment = body.comment.strip()
    art.reviewed_by = user.id
    art.reviewed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(art)

    write_audit(db, request, user, "code_artifact_approve", "code_artifact", str(art.id), {"comment": art.review_comment}, 200)
    return serialize_artifact(art)


@router.post("/code/artifacts/{artifact_id}/reject")
def reject_code_artifact(
    artifact_id: int,
    body: ReviewDecisionRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role != "B":
        write_audit(db, request, user, "code_artifact_reject_denied", "code_artifact", str(artifact_id), {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：仅管理员 (B) 可驳回代码产物")

    pid = resolve_project_id(db, user, request)
    art = db.query(CodeArtifact).filter(CodeArtifact.id == artifact_id).first()
    if not art:
        raise AppError(404, "ARTIFACT_NOT_FOUND", "代码产物不存在")
    assert_project_scope(db, user, art.project_id, pid)

    if art.review_status != "pending_review":
        raise AppError(409, "INVALID_REVIEW_TRANSITION", f"当前审查状态 `{art.review_status}` 不可驳回")

    art.review_status = "rejected"
    art.review_comment = body.comment.strip() or "审查未通过"
    art.reviewed_by = user.id
    art.reviewed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(art)

    write_audit(db, request, user, "code_artifact_reject", "code_artifact", str(art.id), {"comment": art.review_comment}, 200)
    return serialize_artifact(art)


@router.get("/code/artifacts")
def list_code_artifacts(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(CodeArtifact).filter(CodeArtifact.project_id == pid)
    if user.role != "B":
        q = q.filter(CodeArtifact.created_by == user.id)
    rows = q.order_by(CodeArtifact.id.desc()).all()
    return {"items": [serialize_artifact(r) for r in rows]}
