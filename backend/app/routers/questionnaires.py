import json
import math
from typing import Any, Dict, List, Optional
import yaml
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app import config
from app.auth import (
    assert_project_scope,
    get_current_user,
    resolve_project_id,
    write_audit,
)
from app.database import get_db
from app.exceptions import AppError
from app.models import (
    QuestionnaireAnswer,
    QuestionnaireTemplate,
    QuestionnaireTemplateVersion,
    User,
)

router = APIRouter(prefix="/api/questionnaires", tags=["Questionnaire Templates"])

ALLOWED_Q_TYPES = {"radio", "checkbox", "text", "number"}


def validate_template_schema(data: Any) -> Dict[str, Any]:
    errors: List[str] = []
    if not isinstance(data, dict):
        raise AppError(422, "INVALID_TEMPLATE_SCHEMA", "问卷模板根节点必须是 JSON/YAML 对象")

    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        errors.append("缺少必填字符串字段 `title`（问卷标题）")

    questions = data.get("questions")
    if not isinstance(questions, list) or len(questions) < 1:
        errors.append("`questions` 必须为非空数组（建议至少 5 题，覆盖板卡/外设/引脚/控制目标/异常处理）")
    else:
        seen_ids = set()
        for idx, q in enumerate(questions):
            prefix = f"questions[{idx}]"
            if not isinstance(q, dict):
                errors.append(f"{prefix} 必须是对象")
                continue
            qid = q.get("id")
            qlabel = q.get("label")
            qtype = q.get("type")
            if not isinstance(qid, str) or not qid.strip():
                errors.append(f"{prefix}.id 必须为非空字符串")
            elif qid in seen_ids:
                errors.append(f"{prefix}.id `{qid}` 重复")
            else:
                seen_ids.add(qid)
            if not isinstance(qlabel, str) or not qlabel.strip():
                errors.append(f"{prefix}.label 必须为非空字符串")
            if qtype not in ALLOWED_Q_TYPES:
                errors.append(f"{prefix}.type `{qtype}` 不合法，仅支持 {sorted(ALLOWED_Q_TYPES)}")
            if qtype in ("radio", "checkbox"):
                opts = q.get("options")
                if not isinstance(opts, list) or len(opts) < 1:
                    errors.append(f"{prefix}.options 在 {qtype} 题型下必须为非空选项数组")

    if errors:
        raise AppError(422, "INVALID_TEMPLATE_SCHEMA", "问卷模板 Schema 校验失败: " + "；".join(errors), details=errors)
    return data


class CreateTemplateRequest(BaseModel):
    project_id: Optional[int] = None
    format: str = "json"
    raw_content: Optional[str] = None
    template_schema: Optional[Dict[str, Any]] = None


class UpdateTemplateRequest(BaseModel):
    template_schema: Dict[str, Any]


class SubmitAnswerRequest(BaseModel):
    project_id: Optional[int] = None
    answers: Dict[str, Any]


@router.get("/templates")
def list_templates(
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    items = (
        db.query(QuestionnaireTemplate)
        .filter(QuestionnaireTemplate.project_id == pid)
        .order_by(QuestionnaireTemplate.id.desc())
        .all()
    )
    return {
        "items": [
            {
                "id": t.id,
                "project_id": t.project_id,
                "name": t.name,
                "current_version": t.current_version,
                "created_by": t.created_by,
                "schema": json.loads(t.schema_json),
                "updated_at": t.updated_at.isoformat() if t.updated_at else None,
            }
            for t in items
        ]
    }


@router.post("/templates")
async def create_template(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ct = (request.headers.get("content-type") or "").lower()
    explicit_pid: Optional[int] = None
    parsed: Any = None

    if "multipart/form-data" in ct:
        form = await request.form()
        if form.get("project_id"):
            try:
                explicit_pid = int(str(form.get("project_id")))
            except ValueError:
                raise AppError(400, "INVALID_PROJECT_ID", "表单参数 project_id 必须为整数")
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise AppError(422, "MISSING_TEMPLATE", "请上传 JSON/YAML 模板文件")
        chunks = []
        total = 0
        while True:
            buf = await upload.read(65536)
            if not buf:
                break
            total += len(buf)
            if total > config.MAX_UPLOAD_BYTES:
                raise AppError(413, "PAYLOAD_TOO_LARGE", f"模板文件大小超出限制 ({config.MAX_UPLOAD_BYTES} bytes)")
            chunks.append(buf)
        raw_bytes = b"".join(chunks)
        raw_text = raw_bytes.decode("utf-8", errors="replace").strip()
        try:
            parsed = yaml.safe_load(raw_text)
        except Exception as exc:
            raise AppError(422, "TEMPLATE_PARSE_ERROR", f"JSON/YAML 解析失败: {exc}")
    else:
        try:
            body_dict = await request.json()
        except Exception as exc:
            raise AppError(422, "TEMPLATE_PARSE_ERROR", f"请求体 JSON 解析失败: {exc}")
        if not isinstance(body_dict, dict):
            raise AppError(422, "VALIDATION_ERROR", "请求体必须为 JSON 对象")
        try:
            body = CreateTemplateRequest(**body_dict)
        except ValidationError as exc:
            raise AppError(422, "VALIDATION_ERROR", "模板请求参数校验失败", details=exc.errors())
        explicit_pid = body.project_id
        if body.template_schema is not None:
            parsed = body.template_schema
        elif body.raw_content is not None:
            raw = body.raw_content.strip()
            try:
                if body.format.lower() == "yaml":
                    parsed = yaml.safe_load(raw)
                else:
                    try:
                        parsed = json.loads(raw)
                    except json.JSONDecodeError:
                        parsed = yaml.safe_load(raw)
            except Exception as exc:
                raise AppError(422, "TEMPLATE_PARSE_ERROR", f"JSON/YAML 解析失败: {exc}")
        else:
            raise AppError(422, "MISSING_TEMPLATE", "请提供 JSON/YAML 模板内容")

    pid = resolve_project_id(db, user, request, explicit_pid)
    validated = validate_template_schema(parsed)
    schema_str = json.dumps(validated, ensure_ascii=False, indent=2)
    tpl = QuestionnaireTemplate(
        project_id=pid,
        name=validated["title"],
        current_version=1,
        schema_json=schema_str,
        created_by=user.id,
    )
    db.add(tpl)
    db.commit()
    db.refresh(tpl)

    db.add(
        QuestionnaireTemplateVersion(
            template_id=tpl.id,
            version=1,
            schema_json=schema_str,
            created_by=user.id,
        )
    )
    db.commit()

    write_audit(db, request, user, "template_upload", "questionnaire_template", str(tpl.id), {"name": tpl.name, "project_id": pid}, 200)
    return {
        "id": tpl.id,
        "project_id": tpl.project_id,
        "name": tpl.name,
        "current_version": tpl.current_version,
        "created_by": tpl.created_by,
        "schema": validated,
    }


@router.get("/templates/{template_id}")
def get_template(
    template_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    tpl = db.query(QuestionnaireTemplate).filter(QuestionnaireTemplate.id == template_id).first()
    if not tpl:
        raise AppError(404, "TEMPLATE_NOT_FOUND", "问卷模板不存在")
    assert_project_scope(db, user, tpl.project_id, pid)

    versions = (
        db.query(QuestionnaireTemplateVersion)
        .filter(QuestionnaireTemplateVersion.template_id == template_id)
        .order_by(QuestionnaireTemplateVersion.version.desc())
        .all()
    )
    return {
        "id": tpl.id,
        "project_id": tpl.project_id,
        "name": tpl.name,
        "current_version": tpl.current_version,
        "created_by": tpl.created_by,
        "schema": json.loads(tpl.schema_json),
        "versions": [
            {
                "version": v.version,
                "created_by": v.created_by,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in versions
        ],
    }


@router.patch("/templates/{template_id}")
def update_template(
    template_id: int,
    body: UpdateTemplateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request)
    tpl = db.query(QuestionnaireTemplate).filter(QuestionnaireTemplate.id == template_id).first()
    if not tpl:
        raise AppError(404, "TEMPLATE_NOT_FOUND", "问卷模板不存在")
    assert_project_scope(db, user, tpl.project_id, pid)

    # RBAC: Only Admin B or the template creator can modify a questionnaire template
    if user.role != "B" and tpl.created_by != user.id:
        write_audit(db, request, user, "template_update_denied", "questionnaire_template", str(tpl.id), {"role": user.role}, 403)
        raise AppError(403, "FORBIDDEN", "权限不足：普通用户不可篡改他人或管理员发布的问卷模板")

    validated = validate_template_schema(body.template_schema)
    new_ver = tpl.current_version + 1
    schema_str = json.dumps(validated, ensure_ascii=False, indent=2)

    tpl.name = validated["title"]
    tpl.current_version = new_ver
    tpl.schema_json = schema_str
    db.add(
        QuestionnaireTemplateVersion(
            template_id=tpl.id,
            version=new_ver,
            schema_json=schema_str,
            created_by=user.id,
        )
    )
    db.commit()
    db.refresh(tpl)

    write_audit(
        db,
        request,
        user,
        "template_update",
        "questionnaire_template",
        str(tpl.id),
        {"new_version": new_ver, "name": tpl.name},
        200,
    )
    return {
        "id": tpl.id,
        "project_id": tpl.project_id,
        "name": tpl.name,
        "current_version": tpl.current_version,
        "schema": validated,
    }


def _validate_answers_against_schema(schema: Dict[str, Any], answers: Dict[str, Any]):
    errors: List[str] = []
    for q in schema.get("questions") or []:
        qid = q.get("id")
        qlabel = q.get("label") or qid
        qtype = q.get("type")
        required = bool(q.get("required", False))
        val = answers.get(qid)

        is_empty = (
            val is None
            or (isinstance(val, str) and not val.strip())
            or (isinstance(val, list) and len(val) == 0)
        )
        if is_empty:
            if required:
                errors.append(f"必填项 `{qid}` ({qlabel}) 不能为空")
            continue

        if qtype == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                try:
                    if isinstance(val, bool):
                        raise ValueError()
                    num_val = float(val)
                except (TypeError, ValueError):
                    errors.append(f"`{qid}` ({qlabel}) 必须为有效数字")
                    continue
            else:
                num_val = float(val)
            if not math.isfinite(num_val):
                errors.append(f"`{qid}` ({qlabel}) 必须为有限数字（禁止 NaN / Inf）")
                continue
            if q.get("min") is not None and num_val < float(q["min"]):
                errors.append(f"`{qid}` ({qlabel}) 不能小于最小值 {q['min']}")
            if q.get("max") is not None and num_val > float(q["max"]):
                errors.append(f"`{qid}` ({qlabel}) 不能大于最大值 {q['max']}")
        elif qtype == "radio":
            opts = q.get("options") or []
            if not isinstance(val, str) or (opts and val not in opts):
                errors.append(f"`{qid}` ({qlabel}) 选项 `{val}` 不在允许范围内: {opts}")
        elif qtype == "checkbox":
            opts = q.get("options") or []
            if not isinstance(val, list) or any(not isinstance(item, str) or (opts and item not in opts) for item in val):
                errors.append(f"`{qid}` ({qlabel}) 多选项包含非法值，允许范围: {opts}")
        elif qtype == "text":
            if not isinstance(val, str):
                errors.append(f"`{qid}` ({qlabel}) 必须为字符串")

    if errors:
        raise AppError(422, "INVALID_ANSWERS", "问卷答案校验失败: " + "；".join(errors), details=errors)


@router.post("/{template_id}/answers")
def submit_answers(
    template_id: int,
    body: SubmitAnswerRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, body.project_id)
    tpl = db.query(QuestionnaireTemplate).filter(QuestionnaireTemplate.id == template_id).first()
    if not tpl:
        raise AppError(404, "TEMPLATE_NOT_FOUND", "问卷模板不存在")
    assert_project_scope(db, user, tpl.project_id, pid)

    schema = json.loads(tpl.schema_json)
    _validate_answers_against_schema(schema, body.answers)

    ans = QuestionnaireAnswer(
        template_id=tpl.id,
        template_version=tpl.current_version,
        project_id=tpl.project_id,
        user_id=user.id,
        answers_json=json.dumps(body.answers, ensure_ascii=False),
    )
    db.add(ans)
    db.commit()
    db.refresh(ans)

    write_audit(
        db,
        request,
        user,
        "questionnaire_answer_submit",
        "questionnaire_answer",
        str(ans.id),
        {"template_id": tpl.id, "template_version": tpl.current_version},
        200,
    )
    return {
        "id": ans.id,
        "project_id": ans.project_id,
        "template_id": ans.template_id,
        "template_version": ans.template_version,
        "answers": body.answers,
        "created_at": ans.created_at.isoformat() if ans.created_at else None,
    }


@router.get("/{template_id}/answers")
def list_answers(
    template_id: int,
    request: Request,
    project_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pid = resolve_project_id(db, user, request, project_id)
    q = db.query(QuestionnaireAnswer).filter(
        QuestionnaireAnswer.template_id == template_id,
        QuestionnaireAnswer.project_id == pid,
    )
    if user.role != "B":
        q = q.filter(QuestionnaireAnswer.user_id == user.id)
    rows = q.order_by(QuestionnaireAnswer.id.desc()).all()
    return {
        "items": [
            {
                "id": r.id,
                "project_id": r.project_id,
                "template_id": r.template_id,
                "template_version": r.template_version,
                "user_id": r.user_id,
                "answers": json.loads(r.answers_json),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }
