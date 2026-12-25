import logging
import os
from pathlib import Path
from dotenv import load_dotenv

logger = logging.getLogger("openplc")

BASE_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BASE_DIR.parent

for env_candidate in (ROOT_DIR / ".env", BASE_DIR / ".env"):
    if env_candidate.exists():
        load_dotenv(env_candidate, override=False)

SERVICE_NAME = "openplc-ai-studio"
SERVICE_VERSION = "2.0.0"
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()

_DEFAULT_DEV_JWT_SECRET = "openplc-ai-studio-dev-secret-change-in-production"
_EXAMPLE_PLACEHOLDER_JWT_SECRET = "change-this-to-a-strong-random-secret-in-production"
_WEAK_JWT_SECRETS = {
    "",
    _DEFAULT_DEV_JWT_SECRET,
    _EXAMPLE_PLACEHOLDER_JWT_SECRET,
}


def resolve_seed_demo_accounts(app_env: str, raw_value: str | None) -> bool:
    """Default to False in production when SEED_DEMO_ACCOUNTS is not explicitly set."""
    if raw_value is None or raw_value.strip() == "":
        return app_env != "production"
    return raw_value.strip().lower() in ("1", "true", "yes")


def validate_jwt_secret(app_env: str, raw_secret: str | None) -> str:
    """Enforce strong, non-placeholder JWT_SECRET (>= 32 chars) in production."""
    secret = (raw_secret or "").strip()
    if app_env == "production":
        if not secret or len(secret) < 32 or secret in _WEAK_JWT_SECRETS:
            raise RuntimeError(
                "SECURITY ERROR: APP_ENV=production 禁止使用空值、弱密钥（<32 字符）、默认开发密钥或 .env.example 占位密钥作为 JWT_SECRET"
            )
        return secret
    if not secret or secret in _WEAK_JWT_SECRETS:
        logger.warning("Using default development JWT_SECRET; set a strong >=32-char JWT_SECRET before production deployment.")
        return secret or _DEFAULT_DEV_JWT_SECRET
    return secret


def validate_bootstrap_admin(username: str | None, password: str | None) -> tuple[str, str]:
    """Validate optional production bootstrap admin credentials (min 8 chars, never admin123)."""
    u = (username or "").strip()
    p = (password or "").strip()
    if not u and not p:
        return "", ""
    if not u or not p:
        raise RuntimeError(
            "SECURITY ERROR: BOOTSTRAP_ADMIN_USERNAME 与 BOOTSTRAP_ADMIN_PASSWORD 必须同时配置"
        )
    if len(p) < 8 or p == "admin123":
        raise RuntimeError(
            "SECURITY ERROR: BOOTSTRAP_ADMIN_PASSWORD 长度必须 >= 8 且禁止使用弱口令 admin123"
        )
    return u, p


SEED_DEMO_ACCOUNTS = resolve_seed_demo_accounts(APP_ENV, os.getenv("SEED_DEMO_ACCOUNTS"))
BOOTSTRAP_ADMIN_USERNAME, BOOTSTRAP_ADMIN_PASSWORD = validate_bootstrap_admin(
    os.getenv("BOOTSTRAP_ADMIN_USERNAME"),
    os.getenv("BOOTSTRAP_ADMIN_PASSWORD"),
)

APP_HOST = os.getenv("APP_HOST", "0.0.0.0")
APP_PORT = int(os.getenv("APP_PORT", "8000"))

JWT_SECRET = validate_jwt_secret(APP_ENV, os.getenv("JWT_SECRET", _DEFAULT_DEV_JWT_SECRET))
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "24"))

COOKIE_NAME = "openplc_session"
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").strip().lower() in ("1", "true", "yes")

_raw_origins = os.getenv(
    "CORS_ALLOW_ORIGINS",
    "http://127.0.0.1:8000,http://localhost:8000,http://localhost:5173,http://127.0.0.1:5173",
)
CORS_ALLOW_ORIGINS = [o.strip() for o in _raw_origins.split(",") if o.strip() and o.strip() != "*"]

PUBLIC_DEMO_RATE_LIMIT = int(os.getenv("PUBLIC_DEMO_RATE_LIMIT", "60"))
AUTH_LOGIN_RATE_LIMIT = int(os.getenv("AUTH_LOGIN_RATE_LIMIT", "15"))
TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "false").strip().lower() in ("1", "true", "yes")
RATE_LIMIT_MAX_BUCKETS = 2048

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))).resolve()
DB_PATH = DATA_DIR / "openplc.db"
FILES_DIR = DATA_DIR / "files"
RELEASES_DIR = DATA_DIR / "releases"
FRONTEND_DIST_DIR = ROOT_DIR / "frontend" / "dist"


def ensure_data_dirs(data_dir: Path | None = None) -> tuple[Path, Path, Path]:
    base = (data_dir or DATA_DIR).resolve()
    files_dir = base / "files"
    releases_dir = base / "releases"
    for d in (base, files_dir, releases_dir):
        d.mkdir(parents=True, exist_ok=True)
    return base, files_dir, releases_dir


ensure_data_dirs(DATA_DIR)

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024)))
DEFAULT_USER_QUOTA_USD = float(os.getenv("DEFAULT_USER_QUOTA_USD", "1.00"))
RING_LOG_LIMIT = 500

# LLM Providers (server env keys are optional; runtime BYOK is supported in-memory per request)
LLM_PROVIDERS = {
    os.getenv("LLM_PROVIDER_NAME", "openai_compatible"): {
        "name": os.getenv("LLM_PROVIDER_NAME", "openai_compatible"),
        "display_name": "OpenAI Compatible LLM (Env / BYOK)",
        "type": "openai_compatible",
        "base_url": os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/"),
        "api_key_env": "LLM_API_KEY",
        "default_model": os.getenv("LLM_MODEL", "deepseek-chat"),
        "models": [
            os.getenv("LLM_MODEL", "deepseek-chat"),
            "gpt-4o-mini",
            "qwen-plus",
        ],
        "prompt_price_per_1k": float(os.getenv("LLM_PROMPT_PRICE_PER_1K", "0.0002")),
        "completion_price_per_1k": float(os.getenv("LLM_COMPLETION_PRICE_PER_1K", "0.0006")),
    },
    os.getenv("MOCK_PROVIDER_NAME", "mock_plc"): {
        "name": os.getenv("MOCK_PROVIDER_NAME", "mock_plc"),
        "display_name": "Built-in PLC Simulator LLM (Offline Mock)",
        "type": "mock",
        "base_url": "",
        "api_key_env": "",
        "default_model": os.getenv("MOCK_MODEL", "plc-micropython-v1"),
        "models": [
            os.getenv("MOCK_MODEL", "plc-micropython-v1"),
            "plc-micropython-pro",
        ],
        "prompt_price_per_1k": float(os.getenv("MOCK_PROMPT_PRICE_PER_1K", "0.0001")),
        "completion_price_per_1k": float(os.getenv("MOCK_COMPLETION_PRICE_PER_1K", "0.0003")),
    },
}


def get_provider_key_by_type(provider_type: str) -> str | None:
    for key, cfg in LLM_PROVIDERS.items():
        if cfg.get("type") == provider_type:
            return key
    return None


def get_default_real_provider_key() -> str | None:
    return get_provider_key_by_type("openai_compatible")


def get_default_mock_provider_key() -> str:
    return get_provider_key_by_type("mock") or next(iter(LLM_PROVIDERS.keys()))


def get_provider_api_key(provider_key: str | None) -> str:
    if not provider_key or provider_key not in LLM_PROVIDERS:
        return ""
    env_name = LLM_PROVIDERS[provider_key].get("api_key_env", "")
    return os.getenv(env_name, "").strip() if env_name else ""

PYTHON_API_WHITELIST = [
    "machine.Pin",
    "machine.ADC",
    "machine.PWM",
    "machine.I2C",
    "machine.SPI",
    "machine.UART",
    "machine.Timer",
    "time.sleep",
    "time.sleep_ms",
    "time.ticks_ms",
    "json.load",
    "json.dumps",
    "plc_sdk.read_channel",
    "plc_sdk.write_relay",
    "plc_sdk.set_pwm",
    "plc_sdk.log",
]

FORBIDDEN_CODE_PATTERNS = [
    ("#include", "禁止生成底层 C/C++ 固件代码"),
    ("machine.mem8", "禁止直接访问底层寄存器 mem8"),
    ("machine.mem16", "禁止直接访问底层寄存器 mem16"),
    ("machine.mem32", "禁止直接访问底层寄存器 mem32"),
    ("esp_partition", "禁止操作 Flash 分区表"),
    ("bootloader", "禁止修改引导程序"),
    ("ctypes", "禁止调用底层 ctypes 内存接口"),
    ("os.system", "禁止执行系统级命令"),
    ("subprocess", "禁止启动子进程"),
    ("eval(", "禁止使用不安全的 eval"),
    ("exec(", "禁止使用不安全的 exec"),
    ("__import__(", "禁止动态导入任意模块"),
]
