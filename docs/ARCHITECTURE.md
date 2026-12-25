# OpenPLC-AI-Studio v2.0 架构与安全设计文档

本文档描述 OpenPLC-AI-Studio 的系统分层、核心状态机门禁、混合 RAG 引擎、AST 安全沙箱与 BLE 中继传输协议。

## 1. 系统总体架构

```mermaid
flowchart TB
    subgraph Clients["客户端层"]
        Web["Vue 3 工业 SaaS 工作台\n(HttpOnly Cookie · 内存 BYOK)"]
        MP["微信小程序 BLE 中继端\n(Bearer JWT · SimulatedBleDevice)"]
    end

    subgraph Backend["FastAPI 单体服务 (Python 3.11)"]
        Auth["双通道鉴权 & 多项目隔离中间件\n(Cookie / Bearer · X-Project-ID · RBAC)"]
        RAG["轻量混合 RAG 引擎\n(权限前置过滤 · 256维向量 + BM25 RRF)"]
        Flow["问卷模板 & 流程图状态机\n(JSON 真源 · SHA-256 不可变快照)"]
        CodeAI["MicroPython 代码生成 & AST 安全沙箱\n(导入/调用/属性防别名逃逸 · GPIO 白名单)"]
        Review["AI 代码评审器 & 审批门禁\n(pending_review -> approved / rejected)"]
        Deploy["发布包 & 严格下载状态机\n(6件套不可变 ZIP · CRC32 · attempt_id)"]
        LLM["LLM 路由适配器\n(Offline Mock / OpenAI-Compatible + SSRF 防护)"]
    end

    subgraph Storage["持久化层"]
        DB["SQLite WAL\n(业务表 · RagChunk · ChatSession · AuditLog)"]
        FS["本地安全存储\n(RAG 原文 · 不可变 Release ZIP)"]
    end

    Web --> Auth
    MP --> Auth
    Auth --> RAG
    Auth --> Flow
    Auth --> CodeAI
    Auth --> Review
    Auth --> Deploy
    CodeAI --> LLM
    Review --> LLM
    RAG --> DB
    RAG --> FS
    Flow --> DB
    CodeAI --> DB
    Review --> DB
    Deploy --> DB
    Deploy --> FS
```

## 2. 双门禁全链路状态机

OpenPLC-AI-Studio 通过两道强门禁防止“需求漂移”与“未经验证代码直接下发至硬件”：

```mermaid
sequenceDiagram
    participant E as 工程师 (Role A/B)
    participant S as OpenPLC Server
    participant AST as AST 安全沙箱 & AI 评审器
    participant B as 管理员 (Role B)
    participant D as 模拟 PLC 设备 / BLE 中继

    E->>S: 1. 填写硬件需求问卷 -> 生成流程图草案 (draft)
    E->>S: 2. Vue Flow 拖拽编排 & 保存布局 (若已确认则自动回退 draft)
    E->>S: 3. 确认锁定流程图 (POST /api/flows/{id}/confirm)
    S-->>E: 写入不可变 FlowchartVersion (计算 SHA-256 snapshot_hash)

    Note over E,S: 门禁 1：未确认或 snapshot_hash 不一致调用 /api/code/generate 返回 409

    E->>S: 4. 触发代码生成 (支持 Mock 或内存 BYOK 真实模型)
    S->>AST: 5. MicroPythonSafetyVisitor 静态安全分析 + 引脚白名单核验
    AST-->>S: 输出结构化校验报告 + AI 安全/逻辑评审报告 (overall_score)
    S-->>E: 产物落盘为 pending_review

    Note over E,S: 门禁 2：未 approved 产物调用 /api/releases 返回 409 CODE_NOT_APPROVED

    B->>S: 6. 管理员独立审查批准 (POST /api/code/artifacts/{id}/approve)
    B->>S: 7. 生成不可变 6 件套发布包 (固定绑定 FlowchartVersion 快照)
    D->>S: 8. 拉取 ZIP (CLIENT_FETCHED) -> BEGIN -> DATA(CRC32)/ACK -> END(SHA-256) -> COMMIT
    S-->>D: 仅设备端 COMMIT ACK 后任务状态变为 COMMITTED
```

## 3. 核心安全与隔离机制

| 安全域 | 实现策略 | 关键防线 |
| :--- | :--- | :--- |
| **双通道会话鉴权** | Web 端强制 `HttpOnly + SameSite=Strict` Cookie；小程序端使用 `Authorization: Bearer <jwt>` | 彻底禁用 URL `?token=`；前端代码禁止 `localStorage` / `sessionStorage` 存储会话或密钥 |
| **多项目租户隔离** | 所有业务接口强制解析并校验 `project_id` 与 `ProjectMember` 归属 | 省略 `X-Project-ID` 不再降级全库查询；跨项目访问返回 `403 PROJECT_ACCESS_DENIED` |
| **BYOK 零留痕与 SSRF 防护** | 前端仅保存在响应式内存，通过 `X-LLM-API-Key` / `X-LLM-Base-URL` 透传 | 严禁落盘、严禁写审计/错误日志（递归脱敏 `redact_obj`）；自定义 Base URL 强制 `https://` 且拦截私网/回环/CGNAT(RFC 6598)/链路本地 IP，且禁止携带服务端 `LLM_API_KEY` 发往自定义 Base URL |
| **AST 安全沙箱** | `MicroPythonSafetyVisitor` 遍历完整 Python AST | 拦截模块导入黑名单、动态调用别名逃逸（如 `e=eval`、`imp=__import__`、`op=open`）、`machine` 危险属性（如 `reset`/`mem32`）以及别名引脚逃逸（如 `P=Pin; P(99)`），强制核验设备硬件引脚白名单 |
| **混合 RAG 权限防拼凑** | 256 维本地哈希稠密向量 + BM25 + RRF 融合检索 | 检索前置执行 `project_id` + `scope/owner_id` 权限过滤；Role A 仅返回固定长度前缀摘要与粗粒度 `relevance` 档位，无法通过构造查询滑窗拼凑完整原文 |
| **文件上传与下载安全** | 流式读取分块校验大小上限（超限返回 `413`） | 拦截 POSIX/Windows 路径穿越（`../` 与 `..\`），下载响应头使用 RFC 5987 编码防头注入 |

## 4. BLE 中继协议与模拟设备状态机

- **单帧分块上限**：`chunkMax = min(MTU - 3, CHARACTERISTIC_BYTES)`（默认 `min(247 - 3, 200) = 200B`）。
- **逐帧完整性校验**：每一帧 `DATA` 必须提供 `seq`、`offset`、`chunk_size` 与 8 位小写十六进制 IEEE 802.3 `crc32`（与 Python `zlib.crc32` 字节级一致），缺失或篡改返回 `409 CRC_REQUIRED` / `409 CRC_MISMATCH`。
- **轮次隔离 (`attempt_id`)**：每次 `BEGIN` 递增 `attempt_id` 并重置确认偏移，`ACK` 仅允许匹配当前轮次的 `DATA` 帧，防止跨轮次重放。
- **断点续传 (`FAILED -> RESUME`)**：链路中断后模拟设备保留 `rxBuffer` 与 `receivedOffset`，重连后严格按设备已确认偏移续传。
- **设备侧独立整包核验 (`END -> VERIFYING -> COMMIT`)**：模拟设备对完整 `rxBuffer` 独立重算 `SHA-256`，一致后进入 `VERIFYING`，收到设备 `COMMIT ACK` 后服务端方落盘 `COMMITTED`。
