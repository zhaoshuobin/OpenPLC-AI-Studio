from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from app.database import Base


def utcnow():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    password_hash = Column(String(256), nullable=False)
    role = Column(String(8), nullable=False, default="A")  # 'A' Contributor | 'B' Admin
    can_upload = Column(Boolean, nullable=False, default=True)
    can_download = Column(Boolean, nullable=False, default=False)
    can_generate = Column(Boolean, nullable=False, default=True)
    active = Column(Boolean, nullable=False, default=True)
    token_version = Column(Integer, nullable=False, default=1)
    quota_usd = Column(Float, nullable=False, default=1.0)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(128), nullable=False)
    description = Column(Text, default="")
    tenant_key = Column(String(64), nullable=False, default="tenant-default", index=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class ProjectMember(Base):
    """Explicit project membership for strict multi-project tenant isolation."""

    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_member"),)

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role_in_project = Column(String(16), nullable=False, default="member")  # owner | member
    created_at = Column(DateTime(timezone=True), default=utcnow)


class Device(Base):
    __tablename__ = "devices"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    device_uid = Column(String(128), unique=True, nullable=False, index=True)
    name = Column(String(128), nullable=False)
    chip = Column(String(64), nullable=False, default="ESP32-S3")
    board = Column(String(64), nullable=False, default="AI-PLC-S3-V2")
    firmware_version = Column(String(64), nullable=False, default="v2.1.0")
    capability_version = Column(String(64), nullable=False, default="cap-2.1.0")
    last_online = Column(DateTime(timezone=True), default=utcnow)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class DeviceCapability(Base):
    __tablename__ = "device_capabilities"

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False, index=True)
    capability_version = Column(String(64), nullable=False)
    firmware_version = Column(String(64), nullable=False)
    payload_json = Column(Text, nullable=False)
    conflicts_json = Column(Text, nullable=False, default="[]")
    reported_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class RagDocument(Base):
    __tablename__ = "rag_documents"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    scope = Column(String(16), nullable=False, default="public", index=True)  # public | private
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    title = Column(String(256), nullable=False)
    current_version = Column(String(32), nullable=False, default="v1.0.0")
    board = Column(String(64), nullable=False, default="")
    firmware = Column(String(64), nullable=False, default="")
    industry_tags_json = Column(Text, nullable=False, default="[]")
    checksum = Column(String(64), nullable=False)
    filename = Column(String(256), nullable=False)
    storage_path = Column(String(512), nullable=False)
    content_text = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RagDocumentVersion(Base):
    __tablename__ = "rag_document_versions"

    id = Column(Integer, primary_key=True, index=True)
    doc_id = Column(Integer, ForeignKey("rag_documents.id"), nullable=False, index=True)
    version = Column(String(32), nullable=False)
    title = Column(String(256), nullable=False)
    board = Column(String(64), nullable=False, default="")
    firmware = Column(String(64), nullable=False, default="")
    industry_tags_json = Column(Text, nullable=False, default="[]")
    checksum = Column(String(64), nullable=False)
    content_text = Column(Text, nullable=False)
    storage_path = Column(String(512), nullable=False)
    modified_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class RagChunk(Base):
    """Chunked document segments with BM25 terms and L2-normalized dense vectors for hybrid RAG."""

    __tablename__ = "rag_chunks"

    id = Column(Integer, primary_key=True, index=True)
    doc_id = Column(Integer, ForeignKey("rag_documents.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    scope = Column(String(16), nullable=False, default="public", index=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    board = Column(String(64), nullable=False, default="")
    firmware = Column(String(64), nullable=False, default="")
    chunk_index = Column(Integer, nullable=False, default=0)
    content = Column(Text, nullable=False)
    char_len = Column(Integer, nullable=False, default=0)
    vector_json = Column(Text, nullable=False, default="[]")
    terms_json = Column(Text, nullable=False, default="{}")
    embedding_model = Column(String(64), nullable=False, default="local-char-vec-v1")
    created_at = Column(DateTime(timezone=True), default=utcnow)


class QuestionnaireTemplate(Base):
    __tablename__ = "questionnaire_templates"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    name = Column(String(256), nullable=False)
    current_version = Column(Integer, nullable=False, default=1)
    schema_json = Column(Text, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class QuestionnaireTemplateVersion(Base):
    __tablename__ = "questionnaire_template_versions"

    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(Integer, ForeignKey("questionnaire_templates.id"), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    schema_json = Column(Text, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class QuestionnaireAnswer(Base):
    __tablename__ = "questionnaire_answers"

    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(Integer, ForeignKey("questionnaire_templates.id"), nullable=False, index=True)
    template_version = Column(Integer, nullable=False)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    answers_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class Flowchart(Base):
    __tablename__ = "flowcharts"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=True)
    answer_id = Column(Integer, ForeignKey("questionnaire_answers.id"), nullable=True)
    name = Column(String(256), nullable=False)
    status = Column(String(16), nullable=False, default="draft")  # draft | confirmed
    version = Column(Integer, nullable=False, default=1)
    nodes_json = Column(Text, nullable=False)
    edges_json = Column(Text, nullable=False)
    mermaid_text = Column(Text, nullable=False)
    confirmed_by = Column(String(64), nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    snapshot_hash = Column(String(64), nullable=True)
    frozen_package_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class FlowchartVersion(Base):
    __tablename__ = "flowchart_versions"

    id = Column(Integer, primary_key=True, index=True)
    flow_id = Column(Integer, ForeignKey("flowcharts.id"), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    status = Column(String(16), nullable=False)
    nodes_json = Column(Text, nullable=False)
    edges_json = Column(Text, nullable=False)
    mermaid_text = Column(Text, nullable=False)
    snapshot_hash = Column(String(64), nullable=True)
    saved_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class CodeArtifact(Base):
    __tablename__ = "code_artifacts"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    flow_id = Column(Integer, ForeignKey("flowcharts.id"), nullable=False, index=True)
    flow_version = Column(Integer, nullable=False)
    snapshot_hash = Column(String(64), nullable=False)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    capability_version = Column(String(64), nullable=False)
    provider = Column(String(64), nullable=False)
    model = Column(String(128), nullable=False)
    main_py = Column(Text, nullable=False)
    config_json = Column(Text, nullable=False)
    io_binding_json = Column(Text, nullable=False)
    validation_report_json = Column(Text, nullable=False)
    design_notes = Column(Text, nullable=False, default="")
    review_status = Column(String(24), nullable=False, default="pending_review")  # pending_review | approved | rejected
    ai_review_report_json = Column(Text, nullable=False, default="{}")
    review_comment = Column(Text, nullable=False, default="")
    reviewed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class ReleasePackage(Base):
    __tablename__ = "release_packages"

    id = Column(Integer, primary_key=True, index=True)
    release_id = Column(String(64), unique=True, nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    code_artifact_id = Column(Integer, ForeignKey("code_artifacts.id"), nullable=False)
    flow_id = Column(Integer, ForeignKey("flowcharts.id"), nullable=False)
    flow_version = Column(Integer, nullable=False)
    snapshot_hash = Column(String(64), nullable=False)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    capability_version = Column(String(64), nullable=False)
    api_version = Column(String(32), nullable=False, default="1.0")
    manifest_json = Column(Text, nullable=False)
    zip_path = Column(String(512), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class DownloadTask(Base):
    __tablename__ = "download_tasks"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    release_id = Column(Integer, ForeignKey("release_packages.id"), nullable=False)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    status = Column(String(32), nullable=False, default="CREATED")
    attempt_id = Column(Integer, nullable=False, default=0)
    total_bytes = Column(Integer, nullable=False, default=0)
    confirmed_offset = Column(Integer, nullable=False, default=0)
    last_seq = Column(Integer, nullable=False, default=0)
    expected_sha256 = Column(String(64), nullable=False, default="")
    committed_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class DownloadEvent(Base):
    __tablename__ = "download_events"
    __table_args__ = (UniqueConstraint("task_id", "event_key", name="uq_task_event_key"),)

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(Integer, ForeignKey("download_tasks.id"), nullable=False, index=True)
    attempt_id = Column(Integer, nullable=False, default=0, index=True)
    event_key = Column(String(128), nullable=False)
    event_type = Column(String(32), nullable=False)
    seq = Column(Integer, nullable=False, default=0)
    offset = Column(Integer, nullable=False, default=0)
    chunk_size = Column(Integer, nullable=False, default=0)
    crc32 = Column(String(16), nullable=False, default="")
    payload_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), default=utcnow)


class RunLog(Base):
    __tablename__ = "run_logs"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False, index=True)
    level = Column(String(16), nullable=False, default="INFO")
    message = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class RuntimeAction(Base):
    __tablename__ = "runtime_actions"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False, index=True)
    action = Column(String(32), nullable=False)  # start | stop | repl | status
    payload = Column(Text, default="")
    result = Column(Text, default="")
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class LlmCall(Base):
    __tablename__ = "llm_calls"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    provider = Column(String(64), nullable=False)
    model = Column(String(128), nullable=False)
    purpose = Column(String(64), nullable=False, default="chat")
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    cost_usd = Column(Float, nullable=False, default=0.0)
    status = Column(String(32), nullable=False, default="success")
    created_at = Column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(String(64), nullable=False, default="")
    user_id = Column(Integer, nullable=True, index=True)
    username = Column(String(64), nullable=False, default="anonymous")
    role = Column(String(8), nullable=False, default="-")
    action = Column(String(64), nullable=False, index=True)
    resource_type = Column(String(64), nullable=False, default="")
    resource_id = Column(String(64), nullable=False, default="")
    detail_json = Column(Text, nullable=False, default="{}")
    status_code = Column(Integer, nullable=False, default=200)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class AgentMemory(Base):
    __tablename__ = "agent_memories"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    scope = Column(String(16), nullable=False, default="private", index=True)  # public | private
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    summary = Column(Text, nullable=False)
    source_refs_json = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime(timezone=True), default=utcnow)


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    title = Column(String(200), nullable=False, default="新对话")
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String(16), nullable=False)  # user | assistant
    content = Column(Text, nullable=False)
    citations_json = Column(Text, nullable=False, default="[]")
    provider = Column(String(64), nullable=False, default="")
    model = Column(String(128), nullable=False, default="")
    execution_mode = Column(String(32), nullable=False, default="")
    usage_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), default=utcnow)
