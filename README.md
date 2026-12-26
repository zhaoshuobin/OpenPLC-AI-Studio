# OpenPLC-AI-Studio

[![CI](https://github.com/zhaoshuobin/OpenPLC-AI-Studio/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)
![Vue 3](https://img.shields.io/badge/Vue-3.5-4FC08D?logo=vue.js&logoColor=white)
![MicroPython](https://img.shields.io/badge/Target-MicroPython%201.23-2B2728)

**OpenPLC-AI-Studio** 是一个面向开放式工业 PLC 控制器（ESP32-S3 / MicroPython）的开源 AI 辅助编程、安全审查与固件发布工作台。平台将 **轻量混合 RAG 知识库、可视化控制流程图门禁、MicroPython AST 安全沙箱、AI 代码评审器与断点续传下发协议** 整合为开箱即用的单端口全栈系统。

---

## 工作台界面预览

**1. 需求问卷 → Vue Flow 可视化流程图 → SHA-256 锁定门禁 & Mermaid 实时渲染**

![需求问卷与可视化流程图门禁](docs/images/workbench-flowchart-gate.png)

**2. MicroPython 代码生成 → AST 沙箱 & AI 评审（100/100）→ 6 件套不可变发布包 & CRC32 断点续传下发**

![代码生成、AST/AI安全评审与模拟下发闭环](docs/images/workbench-code-review-deploy.png)

---

## 核心特性

- **双门禁工程闭环（防需求漂移 & 防未审代码下发）**
  - **门禁 1（流程图锁定）**：问卷动态生成 Vue Flow 可视化控制流程图（支持节点拖拽持久化、Shift 框选批量圈改与 Mermaid 实时渲染），必须点击确认生成不可变 `SHA-256` 快照后才允许生成代码（未锁定返回 `409`）。
  - **门禁 2（AST + AI 审查确认）**：生成的 MicroPython 产物自动进入 `pending_review`，经 **真 AST 安全沙箱** 与 **AI 安全/逻辑评审器** 输出结构化报告，必须经管理员审查批准后方可构建不可变 6 件套发布包（未批准返回 `409 CODE_NOT_APPROVED`）。
- **真 AST 安全沙箱与硬件引脚白名单**
  - 基于 Python `ast` 实现 `MicroPythonSafetyVisitor`，阻断危险模块导入、动态调用别名逃逸（如 `e=eval` / `imp=__import__` / `op=open`）、`machine` 危险属性调用，并对照设备能力快照静态核验 GPIO 引脚白名单。
- **零外部中间件的轻量混合 RAG**
  - SQLite WAL 持久化分块索引，内置 **256 维本地稠密向量 + BM25 + RRF 融合检索**，严格执行检索前置权限过滤与固定前缀摘要防拼凑机制。
- **多轮上下文 AI 助手 & BYOK 零留痕模式**
  - 默认内置离线 Mock LLM（零配置可完整体验全流程）；支持在前端填写 **BYOK（Bring Your Own Key）** 临时 API Key 体验任意 OpenAI 兼容真实大模型，密钥仅存在于浏览器响应式内存与当次请求头，**绝不写入 `localStorage`、数据库或任何日志**，并内置 SSRF 与服务端密钥防窃取保护。
- **生产级安全与容器加固**
  - 双通道鉴权（`HttpOnly + SameSite=Strict` Cookie / Bearer JWT）+ `token_version` 登出/改密（`POST /api/auth/change-password`）立即吊销；
  - 线程安全可回收内存限流器（支持 `TRUST_PROXY_HEADERS` 反代开关）、安全响应头、500 脱敏日志与生产环境强 `JWT_SECRET` 启动守卫；
  - 多阶段非 root 容器镜像（`USER appuser` + `HEALTHCHECK` + `.dockerignore` 隔离宿主机敏感产物）。
- **工业 SaaS 风格 Web 工作台 & 微信小程序 BLE 模拟中继**
  - 深色导航 + 浅色主工作台，集成 ECharts 模型计费可视化与全局审计日志；配套零依赖微信小程序 BLE 中继端（`SimulatedBleDevice` 真实接收缓冲、逐帧 IEEE CRC-32、断线 `RESUME` 与设备侧独立 SHA-256 核验）。

---

## 系统架构概览

```mermaid
flowchart LR
    Web["Vue 3 工作台\n(HttpOnly Cookie · 内存 BYOK)"] --> API["FastAPI 单端口服务"]
    MP["微信小程序 BLE 中继\n(Bearer JWT · SimulatedBleDevice)"] --> API
    API --> RAG["混合 RAG\n(BM25 + 向量 RRF)"]
    API --> Flow["流程图门禁\n(SHA-256 快照)"]
    API --> AST["AST 沙箱 & AI 评审\n(409 审批门禁)"]
    API --> Rel["不可变 6 件套发布\n(CRC32 / RESUME / COMMIT)"]
    API --> DB[("SQLite WAL")]
```

详细架构、安全边界与状态机规范请参阅 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

---

## 快速开始

### 方式一：Docker Compose 一键部署（推荐）

```bash
git clone https://github.com/zhaoshuobin/OpenPLC-AI-Studio.git
cd OpenPLC-AI-Studio
cp .env.example .env
docker compose up --build -d
```

服务启动后访问 **http://127.0.0.1:8000**（容器内置多阶段构建，单端口同时托管前端 SPA 与后端 REST API）。

### 方式二：本地开发运行

#### 1. 启动后端（Python 3.10+）

```bash
cd backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

#### 2. 启动前端（Node.js 20+）

```bash
cd frontend
npm ci
npm run dev
```

前端开发服务器默认运行在 `http://127.0.0.1:5173`，自动代理 `/api` 至 `127.0.0.1:8000`。若需打包后由后端单端口直接托管：

```bash
cd frontend && npm run build
```

---

## 默认演示账号与 BYOK 配置

系统首次启动时自动初始化干净的示范项目（`#1 智能温控产线项目`）与默认设备（`ESP32-S3-PLC-001`）：

| 角色 | 用户名 | 初始密码 | 权限范围 |
| :--- | :--- | :--- | :--- |
| **管理员 (Role B)** | `admin` | `admin123` | 全局管理、代码审查批准/驳回、RAG 原文下载/导出、用户与设备能力管理、全局审计 |
| **工程师 (Role A)** | `engineer_a` | `user123` | 项目内问卷/流程图/代码生成、多轮 AI 助手、RAG 混合检索（受控前缀摘要）、个人计费视图 |

- **配置真实大模型（两种方式）**：
  1. **Web 端 BYOK（推荐公网体验）**：点击左下角「配置 BYOK 临时密钥」，输入自己的 OpenAI 兼容 API Key 与 `https://` Base URL（刷新页面即销毁，后端严禁落盘和记录日志）。
  2. **服务端环境变量**：在 `.env` 中配置 `LLM_API_KEY`、`LLM_BASE_URL` 与 `LLM_MODEL`（请勿将真实 `.env` 提交到 Git）。

---

## 测试与安全验证

本项目配备分层自动化测试与 GitHub Actions CI（`ruff` 静态检查、39 项后端红队单测、前端类型检查与构建、8 项小程序协议单测、密钥与 Web Storage 扫描、多阶段非 root Docker 镜像构建验证）：

```bash
# 1. 后端静态检查 + 功能与安全红队测试 (39 项)
ruff check --select E9,F63,F7,F82,F401 backend/app scripts
pytest -v

# 2. 前端 TypeScript 校验与生产构建
cd frontend && npm run typecheck && npm run build && cd ..

# 3. 微信小程序 BLE 中继协议零依赖单测 (8 项)
node miniprogram/tests/test_ble_protocol.cjs

# 4. 密钥泄露与前端 Storage 禁用安全扫描
python scripts/check_secrets.py

# 5. 可选：本地 Playwright 全栈浏览器 E2E 回归（需先启动本地 8000 端口服务）
python scripts/qa_ui_playwright.py http://127.0.0.1:8000
```

---

## 仓库目录结构

```text
OpenPLC-AI-Studio/
├── .github/workflows/ci.yml      # GitHub Actions 五维 CI 流水线（含 ruff + Docker 构建校验）
├── .dockerignore                 # 隔离本地密钥、虚拟环境与宿主机产物
├── backend/                      # FastAPI + SQLite WAL + 混合 RAG + AST 安全沙箱 + 39 项红队单测
├── frontend/                     # Vue 3 + Tailwind CSS + Vue Flow + Mermaid + ECharts 工业工作台
├── miniprogram/                  # 零依赖微信小程序 BLE 模拟中继终端 + 8 项 Node 协议单测
├── scripts/
│   ├── check_secrets.py          # 密钥泄露 / localStorage 禁用 / AppID 静态扫描器
│   └── qa_ui_playwright.py       # 本地/手动 Playwright 浏览器 E2E 巡检脚本
├── docs/ARCHITECTURE.md          # 架构、安全边界与 BLE 协议白皮书
├── Dockerfile                    # Node 20 + Python 3.11 非 root (appuser) 多阶段构建镜像
├── docker-compose.yml            # 一键容器化编排（支持 APP_ENV / TRUST_PROXY_HEADERS 透传）
└── .env.example                  # 环境变量配置模板（零密钥）
```

> ⚠️ **模拟设备说明**：Web 端模拟下发与 `miniprogram/` 微信小程序均采用**模拟 BLE 设备桩（`SimulatedBleDevice`），未在物理蓝牙硬件上做真机验证**；协议层完整实现了分块上限协商、逐帧 IEEE CRC-32、设备侧缓冲拼接、断线 `RESUME` 与整包 SHA-256 核验。

---

## License

本项目基于 [MIT License](LICENSE) 开源。
