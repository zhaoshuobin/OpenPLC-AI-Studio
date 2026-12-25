import hashlib
import json
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import config, database
from app.auth import hash_password
from app.models import (
    Device,
    DeviceCapability,
    Project,
    ProjectMember,
    QuestionnaireTemplate,
    QuestionnaireTemplateVersion,
    RagDocument,
    RagDocumentVersion,
    User,
)


DEFAULT_CAPABILITY = {
    "chip": "ESP32-S3",
    "board": "AI-PLC-S3-V2",
    "firmware_version": "v2.1.0",
    "protocol_version": "ble-ota-1.0",
    "capability_version": "cap-2.1.0",
    "api_version": "1.0",
    "channel_groups": [
        {"group": "DI", "ports": ["GPIO4", "GPIO5", "GPIO6", "GPIO7"], "modes": ["INPUT", "PULL_UP"]},
        {"group": "DO_RELAY", "ports": ["GPIO12", "GPIO13", "GPIO14", "GPIO15"], "modes": ["OUTPUT", "RELAY"]},
        {"group": "AI_ADC", "ports": ["GPIO1", "GPIO2"], "modes": ["ADC_12BIT"]},
        {"group": "PWM", "ports": ["GPIO16", "GPIO17"], "modes": ["PWM_1KHZ", "PWM_5KHZ"]},
    ],
    "pwm_channels": ["GPIO16", "GPIO17"],
    "relay_channels": ["GPIO12", "GPIO13", "GPIO14", "GPIO15"],
    "storage_kb": 4096,
    "ble": {
        "mtu_max": 247,
        "chunk_max": 244,
        "characteristic_bytes": 200,
        "service_uuid": "6E400001-B5A3-F393-E0A9-E50E24DCCA9E",
    },
    "micropython_runtime": {"version": "1.23.0", "modules": ["machine", "time", "json", "plc_sdk"]},
    "resource_limits": {"max_script_bytes": 65536, "max_ram_kb": 256, "max_timers": 4},
}

DEFAULT_TEMPLATE_SCHEMA = {
    "title": "工业温控 PLC 控制需求采集问卷",
    "description": "用于采集目标板卡、外设通道、引脚绑定、控制目标与安全联锁策略",
    "questions": [
        {
            "id": "board_type",
            "label": "目标 PLC 板卡型号",
            "type": "radio",
            "required": True,
            "options": ["AI-PLC-S3-V2 (ESP32-S3)", "AI-PLC-C3-Mini"],
            "default": "AI-PLC-S3-V2 (ESP32-S3)",
        },
        {
            "id": "peripherals",
            "label": "需要接入的外设与通道（多选）",
            "type": "checkbox",
            "required": True,
            "options": [
                "NTC温度传感器(ADC)",
                "加热继电器(DO)",
                "散热风扇(PWM)",
                "急停按钮(DI)",
                "报警蜂鸣器(DO)",
            ],
            "default": ["NTC温度传感器(ADC)", "加热继电器(DO)", "急停按钮(DI)"],
        },
        {
            "id": "pin_mapping",
            "label": "关键引脚绑定说明",
            "type": "text",
            "required": True,
            "default": "ADC=GPIO1, HEATER_RELAY=GPIO12, ESTOP=GPIO4, FAN_PWM=GPIO16",
        },
        {
            "id": "sampling_ms",
            "label": "采样周期 (ms)",
            "type": "number",
            "required": True,
            "min": 100,
            "max": 60000,
            "default": 1000,
        },
        {
            "id": "control_target",
            "label": "核心控制目标描述",
            "type": "text",
            "required": True,
            "default": "温度低于 45°C 开启加热继电器，高于 55°C 关闭加热并启动 60% PWM 风扇散热",
        },
        {
            "id": "exception_policy",
            "label": "传感器异常或急停触发保护策略",
            "type": "radio",
            "required": True,
            "options": ["立即切断所有继电器并上报报警日志", "保持当前状态并重试3次", "切换安全降级模式"],
            "default": "立即切断所有继电器并上报报警日志",
        },
    ],
}


def _ensure_sqlite_migrations():
    with database.engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(users)")).fetchall()}
        if cols and "token_version" not in cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1"))


def init_db_and_seed():
    from app.services.rag_service import index_document_chunks

    config.ensure_data_dirs(config.DATA_DIR)
    database.Base.metadata.create_all(bind=database.engine)
    _ensure_sqlite_migrations()

    # Optional production first-admin bootstrap (works even when SEED_DEMO_ACCOUNTS=false)
    boot_u, boot_p = config.validate_bootstrap_admin(
        config.BOOTSTRAP_ADMIN_USERNAME,
        config.BOOTSTRAP_ADMIN_PASSWORD,
    )
    if boot_u and boot_p:
        db_boot: Session = database.SessionLocal()
        try:
            has_admin = db_boot.query(User).filter(User.role == "B").first()
            if not has_admin:
                boot_admin = User(
                    username=boot_u,
                    password_hash=hash_password(boot_p),
                    role="B",
                    can_upload=True,
                    can_download=True,
                    can_generate=True,
                    active=True,
                    quota_usd=10.0,
                )
                db_boot.add(boot_admin)
                db_boot.commit()
                db_boot.refresh(boot_admin)

                proj = db_boot.query(Project).first()
                if not proj:
                    proj = Project(
                        name="默认工业控制项目",
                        description="生产环境首个管理员初始化工作空间",
                        tenant_key="tenant-default",
                        owner_id=boot_admin.id,
                    )
                    db_boot.add(proj)
                    db_boot.commit()
                    db_boot.refresh(proj)

                exists = (
                    db_boot.query(ProjectMember)
                    .filter(ProjectMember.project_id == proj.id, ProjectMember.user_id == boot_admin.id)
                    .first()
                )
                if not exists:
                    db_boot.add(ProjectMember(project_id=proj.id, user_id=boot_admin.id, role_in_project="owner"))
                    db_boot.commit()
        finally:
            db_boot.close()

    if not config.SEED_DEMO_ACCOUNTS:
        return
    db: Session = database.SessionLocal()
    try:
        admin = db.query(User).filter(User.username == "admin").first()
        if not admin:
            admin = User(
                username="admin",
                password_hash=hash_password("admin123"),
                role="B",
                can_upload=True,
                can_download=True,
                can_generate=True,
                active=True,
                quota_usd=10.0,
            )
            db.add(admin)
            db.commit()
            db.refresh(admin)

        engineer_a = db.query(User).filter(User.username == "engineer_a").first()
        if not engineer_a:
            engineer_a = User(
                username="engineer_a",
                password_hash=hash_password("user123"),
                role="A",
                can_upload=True,
                can_download=False,
                can_generate=True,
                active=True,
                quota_usd=config.DEFAULT_USER_QUOTA_USD,
            )
            db.add(engineer_a)
            db.commit()
            db.refresh(engineer_a)

        project = db.query(Project).first()
        if not project:
            project = Project(
                name="智能温控产线项目",
                description="默认演示项目，内置 AI-PLC-S3-V2 模拟控制器与标准硬件/工艺知识库",
                tenant_key="tenant-default",
                owner_id=admin.id,
            )
            db.add(project)
            db.commit()
            db.refresh(project)

        for u, role_in_proj in ((admin, "owner"), (engineer_a, "member")):
            exists = (
                db.query(ProjectMember)
                .filter(ProjectMember.project_id == project.id, ProjectMember.user_id == u.id)
                .first()
            )
            if not exists:
                db.add(ProjectMember(project_id=project.id, user_id=u.id, role_in_project=role_in_proj))
        db.commit()

        device = db.query(Device).filter(Device.device_uid == "ESP32-S3-PLC-001").first()
        if not device:
            device = Device(
                project_id=project.id,
                device_uid="ESP32-S3-PLC-001",
                name="1号恒温箱模拟控制器",
                chip="ESP32-S3",
                board="AI-PLC-S3-V2",
                firmware_version="v2.1.0",
                capability_version="cap-2.1.0",
            )
            db.add(device)
            db.commit()
            db.refresh(device)

            cap = DeviceCapability(
                device_id=device.id,
                capability_version="cap-2.1.0",
                firmware_version="v2.1.0",
                payload_json=json.dumps(DEFAULT_CAPABILITY, ensure_ascii=False),
                conflicts_json="[]",
                reported_by=admin.id,
            )
            db.add(cap)
            db.commit()

        if db.query(RagDocument).count() == 0:
            pub_text = (
                "# AI-PLC-S3-V2 硬件引脚与安全约束规范 (v2.1.0)\n\n"
                "## 硬件资源总览\n"
                "- 主控芯片：ESP32-S3，运行 MicroPython 1.23.0，用户脚本最大 64KB。\n"
                "- 数字输入 DI：GPIO4, GPIO5, GPIO6, GPIO7，支持 INPUT / PULL_UP，推荐 GPIO4 接入急停干接点。\n"
                "- 继电器输出 DO：GPIO12, GPIO13, GPIO14, GPIO15，高电平吸合，急停或异常触发时必须全部置 0。\n"
                "- 模拟输入 ADC：GPIO1, GPIO2（12-bit 0~4095），推荐 GPIO1 接 NTC 温度采样回路。\n"
                "- PWM 输出通道：GPIO16, GPIO17（1kHz~5kHz），可用于散热风扇无级调速。\n\n"
                "## 安全编程红线\n"
                "- 严禁调用 machine.mem8/16/32、esp_partition、bootloader、ctypes、eval/exec 或底层 C 固件代码。\n"
                "- 主循环必须包含非零 time.sleep_ms 延时以防止看门狗复位。\n"
            )
            pub_hash = hashlib.sha256(pub_text.encode("utf-8")).hexdigest()
            pub_path = config.FILES_DIR / "public_esp32s3_v2.1.0.md"
            pub_path.write_text(pub_text, encoding="utf-8")
            pub_doc = RagDocument(
                project_id=project.id,
                scope="public",
                owner_id=admin.id,
                title="AI-PLC-S3-V2 硬件引脚与安全约束规范",
                current_version="v2.1.0",
                board="AI-PLC-S3-V2",
                firmware="v2.1.0",
                industry_tags_json=json.dumps(["硬件规范", "ESP32-S3", "MicroPython", "安全联锁"], ensure_ascii=False),
                checksum=pub_hash,
                filename="public_esp32s3_v2.1.0.md",
                storage_path=str(pub_path),
                content_text=pub_text,
            )
            db.add(pub_doc)
            db.commit()
            db.refresh(pub_doc)
            db.add(
                RagDocumentVersion(
                    doc_id=pub_doc.id,
                    version="v2.1.0",
                    title=pub_doc.title,
                    board=pub_doc.board,
                    firmware=pub_doc.firmware,
                    industry_tags_json=pub_doc.industry_tags_json,
                    checksum=pub_hash,
                    content_text=pub_text,
                    storage_path=str(pub_path),
                    modified_by=admin.id,
                )
            )
            index_document_chunks(db, pub_doc)

            priv_text = (
                "# 反应釜恒温滞环控制工艺规范 (化工温控)\n\n"
                "## 温度控制曲线\n"
                "- 正常运行目标区间：45°C ~ 55°C，采用双阈值滞环控制防止继电器触点频繁吸合烧蚀。\n"
                "- 采样周期建议设置为 1000ms，低于 45°C 启动 GPIO12 加热继电器，高于 55°C 关闭加热并开启 GPIO16 60% PWM 散热风扇。\n\n"
                "## 超温与急停联锁\n"
                "- 温度超过 80°C 时立即切断所有加热继电器并将风扇拉满至 100% 占空比，同时写入超温报警日志。\n"
                "- 急停信号 GPIO4 检测到低电平时必须在单周期内切断全部输出继电器，严禁自动恢复。\n"
            )
            priv_hash = hashlib.sha256(priv_text.encode("utf-8")).hexdigest()
            priv_path = config.FILES_DIR / "private_reactor_temp.md"
            priv_path.write_text(priv_text, encoding="utf-8")
            priv_doc = RagDocument(
                project_id=project.id,
                scope="private",
                owner_id=engineer_a.id,
                title="反应釜恒温滞环控制工艺规范",
                current_version="v1.0.0",
                board="AI-PLC-S3-V2",
                firmware="v2.1.0",
                industry_tags_json=json.dumps(["化工", "温控工艺", "安全联锁"], ensure_ascii=False),
                checksum=priv_hash,
                filename="private_reactor_temp.md",
                storage_path=str(priv_path),
                content_text=priv_text,
            )
            db.add(priv_doc)
            db.commit()
            db.refresh(priv_doc)
            db.add(
                RagDocumentVersion(
                    doc_id=priv_doc.id,
                    version="v1.0.0",
                    title=priv_doc.title,
                    board=priv_doc.board,
                    firmware=priv_doc.firmware,
                    industry_tags_json=priv_doc.industry_tags_json,
                    checksum=priv_hash,
                    content_text=priv_text,
                    storage_path=str(priv_path),
                    modified_by=engineer_a.id,
                )
            )
            index_document_chunks(db, priv_doc)
            db.commit()

        if db.query(QuestionnaireTemplate).count() == 0:
            schema_str = json.dumps(DEFAULT_TEMPLATE_SCHEMA, ensure_ascii=False, indent=2)
            tpl = QuestionnaireTemplate(
                project_id=project.id,
                name=DEFAULT_TEMPLATE_SCHEMA["title"],
                current_version=1,
                schema_json=schema_str,
                created_by=admin.id,
            )
            db.add(tpl)
            db.commit()
            db.refresh(tpl)
            db.add(
                QuestionnaireTemplateVersion(
                    template_id=tpl.id,
                    version=1,
                    schema_json=schema_str,
                    created_by=admin.id,
                )
            )
            db.commit()
    finally:
        db.close()
