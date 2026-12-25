import contextvars
import logging
import re
import uuid
from typing import Any, Optional
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("openplc.exceptions")

SECURITY_RESPONSE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}

# Per-request BYOK secret holder so redact_sensitive scrubs arbitrary user keys too
current_byok_secret: contextvars.ContextVar[str] = contextvars.ContextVar("current_byok_secret", default="")

SENSITIVE_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_-]{8,})"),
    re.compile(r"(Bearer\s+[A-Za-z0-9._-]{10,})", re.IGNORECASE),
    re.compile(r'("?(?:api_key|x-llm-api-key|password|secret|token)"?\s*[:=]\s*"?)([^",\s}]+)', re.IGNORECASE),
]

SENSITIVE_KEY_TOKENS = ("password", "secret", "token", "api_key", "apikey", "authorization", "x-llm-api-key")


def redact_sensitive(text: str) -> str:
    if not text:
        return text
    out = text
    byok = current_byok_secret.get()
    if byok and len(byok) >= 4:
        out = out.replace(byok, "***BYOK_REDACTED***")
    out = SENSITIVE_PATTERNS[0].sub("sk-***REDACTED***", out)
    out = SENSITIVE_PATTERNS[1].sub("Bearer ***REDACTED***", out)
    out = SENSITIVE_PATTERNS[2].sub(r"\1***REDACTED***", out)
    return out


def _is_sensitive_key(key: str) -> bool:
    low = str(key).lower()
    return any(tok in low for tok in SENSITIVE_KEY_TOKENS)


def redact_obj(obj: Any, drop_validation_input: bool = False) -> Any:
    """Recursively scrub sensitive values from dicts/lists/strings in error details."""
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return redact_sensitive(obj)
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if drop_validation_input and str(k) == "input":
                cleaned[k] = "***OMITTED***"
            elif _is_sensitive_key(k):
                cleaned[k] = "***REDACTED***"
            else:
                cleaned[k] = redact_obj(v, drop_validation_input=drop_validation_input)
        return cleaned
    if isinstance(obj, (list, tuple)):
        return [redact_obj(x, drop_validation_input=drop_validation_input) for x in obj]
    return redact_sensitive(str(obj))


class AppError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: Optional[Any] = None,
    ):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        super().__init__(message)


def get_request_id(request: Request) -> str:
    rid = getattr(request.state, "request_id", None)
    if not rid:
        rid = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = rid
    return rid


async def app_error_handler(request: Request, exc: AppError):
    rid = get_request_id(request)
    return JSONResponse(
        status_code=exc.status_code,
        headers={"X-Request-ID": rid, **SECURITY_RESPONSE_HEADERS},
        content={
            "error": {
                "code": exc.code,
                "message": redact_sensitive(exc.message),
                "details": redact_obj(exc.details),
                "request_id": rid,
            }
        },
    )


async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    rid = get_request_id(request)
    return JSONResponse(
        status_code=exc.status_code,
        headers={"X-Request-ID": rid, **SECURITY_RESPONSE_HEADERS},
        content={
            "error": {
                "code": f"HTTP_{exc.status_code}",
                "message": redact_sensitive(str(exc.detail)),
                "details": None,
                "request_id": rid,
            }
        },
    )


async def validation_exception_handler(request: Request, exc: RequestValidationError):
    rid = get_request_id(request)
    return JSONResponse(
        status_code=422,
        headers={"X-Request-ID": rid, **SECURITY_RESPONSE_HEADERS},
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "请求参数校验失败",
                "details": redact_obj(exc.errors(), drop_validation_input=True),
                "request_id": rid,
            }
        },
    )


async def unhandled_exception_handler(request: Request, exc: Exception):
    rid = get_request_id(request)
    logger.exception(
        "Unhandled server exception [request_id=%s path=%s]: %s",
        rid,
        request.url.path,
        redact_sensitive(str(exc)),
    )
    return JSONResponse(
        status_code=500,
        headers={"X-Request-ID": rid, **SECURITY_RESPONSE_HEADERS},
        content={
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "服务器内部错误",
                "details": None,
                "request_id": rid,
            }
        },
    )
