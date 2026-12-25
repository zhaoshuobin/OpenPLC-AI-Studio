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
SEED_DEMO_ACCOUNTS = os.getenv("SEED_DEMO_ACCOUNTS", "true").strip().lower() in ("1", "true", "yes")

APP_HOST = os.getenv("APP_HOST", "0.0.0.0")
APP_PORT = int(os.getenv("APP_PORT", "8000"))

_DEFAULT_DEV_JWT_SECRET = "openplc-ai-studio-dev-secret-change-in-production"
JWT_SECRET = os.getenv("JWT_SECRET", _DEFAULT_DEV_JWT_SECRET)
if JWT_SECRET == _DEFAULT_DEV_JWT_SECRET:
    if APP_ENV == "production":
        raise RuntimeError("SECURITY ERROR: APP_ENV=production 禁止使用默认 JWT_SECRET，请通过环境变量配置强随机密钥")
    logger.warning("Using default development JWT_SECRET; set JWT_SECRET env var before production deployment.")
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

RAG_EMBEDDING_MODE = os.getenv("RAG_EMBEDDING_MODE", "local").strip().lower()
RAG_EMBEDDING_MODEL = os.getenv("RAG_EMBEDDING_MODEL", "text-embedding-3-small").strip()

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
