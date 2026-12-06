import os
from dotenv import load_dotenv

load_dotenv()


def _normalize_database_url(raw_url: str) -> str:
    """
    Normalize PostgreSQL connection string to use the psycopg v3 driver
    (`postgresql+psycopg://`). Never permits SQLite in production.
    """
    url = (raw_url or "").strip()
    if not url:
        return ""
    if url.startswith("sqlite"):
        raise ValueError("SQLite is forbidden. Use a pooled PostgreSQL connection URL.")
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    elif url.startswith("postgresql+psycopg2://"):
        url = "postgresql+psycopg://" + url[len("postgresql+psycopg2://"):]
    return url


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


class Config:
    """Centralized, stateless configuration loaded from environment variables."""

    ENV: str = os.getenv("FLASK_ENV", os.getenv("ENV", "production")).lower()
    IS_PRODUCTION: bool = bool(os.getenv("VERCEL")) or ENV == "production"

    # Database (Neon.tech / Supabase pooled PostgreSQL)
    DATABASE_URL: str = _normalize_database_url(os.getenv("DATABASE_URL", ""))
    DB_CONNECT_TIMEOUT: int = int(os.getenv("DB_CONNECT_TIMEOUT", "5"))
    DB_STATEMENT_TIMEOUT_MS: int = int(os.getenv("DB_STATEMENT_TIMEOUT_MS", "10000"))

    # JWT Auth (HttpOnly cookie; never Flask session)
    JWT_SECRET: str = os.getenv("JWT_SECRET", "dev-insecure-change-me-in-production-32bytes")
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRY_HOURS: int = int(os.getenv("JWT_EXPIRY_HOURS", "24"))
    COOKIE_NAME: str = "access_token"
    CSRF_COOKIE_NAME: str = "csrf_token"
    COOKIE_SECURE: bool = _env_bool("COOKIE_SECURE", default=IS_PRODUCTION)
    COOKIE_SAMESITE: str = "Lax"

    # Admin bootstrap credentials
    ADMIN_EMAIL: str = os.getenv("ADMIN_EMAIL", "admin@promptwar.edu")
    ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD", "")
    ADMIN_NAME: str = os.getenv("ADMIN_NAME", "Event Admin")
    ADMIN_SEED_KEY: str = os.getenv("ADMIN_SEED_KEY", "")

    # Upstash Redis REST (optional; falls back to Postgres atomic counter if unset)
    UPSTASH_REDIS_REST_URL: str = os.getenv("UPSTASH_REDIS_REST_URL", "").rstrip("/")
    UPSTASH_REDIS_REST_TOKEN: str = os.getenv("UPSTASH_REDIS_REST_TOKEN", "")

    # Cloudinary REST configuration
    CLOUDINARY_CLOUD_NAME: str = os.getenv("CLOUDINARY_CLOUD_NAME", "")
    CLOUDINARY_API_KEY: str = os.getenv("CLOUDINARY_API_KEY", "")
    CLOUDINARY_API_SECRET: str = os.getenv("CLOUDINARY_API_SECRET", "")
    CLOUDINARY_UPLOAD_TIMEOUT_SEC: int = int(os.getenv("CLOUDINARY_UPLOAD_TIMEOUT_SEC", "8"))

    # Upload limits & validation
    MAX_UPLOAD_MB: int = int(os.getenv("MAX_UPLOAD_MB", "5"))
    MAX_UPLOAD_BYTES: int = MAX_UPLOAD_MB * 1024 * 1024
    ALLOWED_IMAGE_MIME_TYPES: frozenset[str] = frozenset({
        "image/jpeg",
        "image/png",
        "image/webp",
    })

    # Optional leaderboard flag
    LEADERBOARD_ENABLED: bool = _env_bool("LEADERBOARD_ENABLED", default=False)
