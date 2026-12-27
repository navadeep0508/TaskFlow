import os
from datetime import timedelta


def _database_uri() -> str:
    raw = os.getenv("DATABASE_URL", "").strip()
    if not raw:
        if os.getenv("VERCEL"):
            return "sqlite:////tmp/taskflow.db"
        return "sqlite:///taskflow.db"
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]
    return raw


class BaseConfig:
    SECRET_KEY = os.getenv("SECRET_KEY")
    SQLALCHEMY_DATABASE_URI = _database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "0") == "1"
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
    UPLOAD_FOLDER = os.getenv(
        "UPLOAD_FOLDER",
        "/tmp/uploads" if os.getenv("VERCEL") else os.path.join("instance", "uploads"),
    )
    AUTO_CREATE_DB = os.getenv("AUTO_CREATE_DB", "1" if os.getenv("VERCEL") else "0") == "1"
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = None
    RATELIMIT_ENABLED = True

    # AI provider (provider-independent configuration)
    AI_PROVIDER = os.getenv("AI_PROVIDER", "openrouter").strip().lower()
    AI_API_KEY = (
        os.getenv("AI_API_KEY", "").strip()
        or os.getenv("NVIDIA_API_KEY", "").strip()
        or os.getenv("OPENROUTER_API_KEY", "").strip()
    )
    AI_MODEL = os.getenv("AI_MODEL", "openai/gpt-4o-mini").strip()
    AI_BASE_URL = os.getenv("AI_BASE_URL", "https://openrouter.ai/api/v1").strip()
    AI_TIMEOUT_SECONDS = float(os.getenv("AI_TIMEOUT_SECONDS", "60"))
    AI_MAX_RETRIES = int(os.getenv("AI_MAX_RETRIES", "2"))
    AI_RATE_LIMIT_PER_HOUR = int(os.getenv("AI_RATE_LIMIT_PER_HOUR", "30"))

    # Outgoing email (optional). Without SMTP, notifications stay in-app only.
    SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM = os.getenv("SMTP_FROM", "TaskFlow <no-reply@taskflow.local>")
    SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "1") == "1"

    INVITATION_TTL_HOURS = int(os.getenv("INVITATION_TTL_HOURS", "168"))
    RESET_TTL_HOURS = int(os.getenv("RESET_TTL_HOURS", "2"))
    ALLOW_REGISTRATION = os.getenv("ALLOW_REGISTRATION", "1") == "1"
    APP_BASE_URL = os.getenv("APP_BASE_URL", "").strip()

    # Firebase Cloud Firestore (Standard edition, free Spark plan).
    # Server-side only: Flask backend authenticates via service account.
    # Browsers never touch Firestore directly.
    FIREBASE_ENABLED = os.getenv("FIREBASE_ENABLED", "0") == "1"
    FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID", "").strip()
    FIREBASE_DATABASE_ID = os.getenv("FIREBASE_DATABASE_ID", "(default)").strip()
    # Raw service-account JSON string (preferred on Vercel) or file path.
    FIREBASE_SERVICE_ACCOUNT_JSON = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()



class DevelopmentConfig(BaseConfig):
    DEBUG = True
    AUTO_CREATE_DB = os.getenv("AUTO_CREATE_DB", "1") == "1"
    RATELIMIT_ENABLED = os.getenv("RATELIMIT_ENABLED", "0") != "1"


class TestingConfig(BaseConfig):
    TESTING = True
    SECRET_KEY = "test-secret-key"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False
    AUTO_CREATE_DB = False
    AI_API_KEY = ""
    ALLOW_REGISTRATION = True
    UPLOAD_FOLDER = os.path.join("instance", "test_uploads")


class ProductionConfig(BaseConfig):
    DEBUG = False
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True

    @staticmethod
    def validate():
        if not os.getenv("SECRET_KEY") or len(os.getenv("SECRET_KEY", "")) < 32:
            raise RuntimeError("SECRET_KEY must be set to a random value of at least 32 characters.")


def get_config():
    env = os.getenv("FLASK_ENV", "production" if os.getenv("RENDER") else "development").lower()
    if env in ("production", "prod"):
        ProductionConfig.validate()
        return ProductionConfig
    if env in ("test", "testing"):
        return TestingConfig
    return DevelopmentConfig
