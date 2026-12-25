import uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import config
from app.exceptions import (
    AppError,
    SECURITY_RESPONSE_HEADERS,
    app_error_handler,
    current_byok_secret,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)
from app.routers import (
    agent_code,
    auth_users,
    billing_audit,
    devices,
    flows,
    questionnaires,
    rag,
    releases_download,
)
from app.seed import init_db_and_seed


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db_and_seed()
    yield


def create_app() -> FastAPI:
    application = FastAPI(
        title="OpenPLC-AI-Studio API",
        version=config.SERVICE_VERSION,
        description="Open-source AI-assisted MicroPython PLC Workbench Server",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ALLOW_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "X-Project-ID",
            "X-LLM-API-Key",
            "X-LLM-Base-URL",
            "X-LLM-Model",
        ],
        expose_headers=["X-Request-ID"],
    )

    @application.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = rid
        byok_key = (request.headers.get("X-LLM-API-Key") or "").strip()
        token = current_byok_secret.set(byok_key)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = rid
            for hdr, val in SECURITY_RESPONSE_HEADERS.items():
                response.headers.setdefault(hdr, val)
            return response
        finally:
            current_byok_secret.reset(token)

    application.add_exception_handler(AppError, app_error_handler)
    application.add_exception_handler(StarletteHTTPException, http_exception_handler)
    application.add_exception_handler(RequestValidationError, validation_exception_handler)
    application.add_exception_handler(Exception, unhandled_exception_handler)

    application.include_router(auth_users.router)
    application.include_router(devices.router)
    application.include_router(rag.router)
    application.include_router(questionnaires.router)
    application.include_router(flows.router)
    application.include_router(agent_code.router)
    application.include_router(releases_download.router)
    application.include_router(billing_audit.router)

    @application.get("/api/health")
    def health():
        return {
            "status": "ok",
            "service": config.SERVICE_NAME,
            "version": config.SERVICE_VERSION,
            "show_demo_accounts": bool(config.SEED_DEMO_ACCOUNTS),
        }

    # Single-port SPA hosting for built Vue 3 frontend
    if config.FRONTEND_DIST_DIR.exists():
        assets_dir = config.FRONTEND_DIST_DIR / "assets"
        if assets_dir.exists():
            application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @application.get("/{full_path:path}")
        def serve_spa(full_path: str):
            if full_path == "api" or full_path.startswith("api/"):
                raise AppError(404, "NOT_FOUND", f"API 路径 /{full_path} 不存在")
            dist_root = config.FRONTEND_DIST_DIR.resolve()
            if full_path:
                candidate = (dist_root / full_path).resolve()
                if not candidate.is_relative_to(dist_root):
                    raise AppError(404, "NOT_FOUND", "请求的静态资源路径无效")
                if candidate.exists() and candidate.is_file():
                    return FileResponse(str(candidate))
            return FileResponse(str(dist_root / "index.html"))

    return application


app = create_app()
