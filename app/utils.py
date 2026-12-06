from datetime import datetime, timedelta, timezone
from functools import wraps
import logging
from typing import Any, Callable

from flask import jsonify, request
from pydantic import ValidationError
import requests
from sqlalchemy.dialects.postgresql import insert as pg_insert
from werkzeug.datastructures import FileStorage

from app.config import Config
from app.db import get_db
from app.models import AuditLog, RateLimitCounter, Round
from app.storage import cloudinary_full_url, cloudinary_thumb_url

logger = logging.getLogger(__name__)


class FileValidationError(ValueError):
    """Raised when an uploaded image fails MIME, magic-byte, or size validation."""
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def get_client_ip() -> str:
    """Extract real client IP behind Vercel's reverse proxy."""
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _detect_image_mime(data: bytes) -> str | None:
    """Inspect magic bytes to confirm actual image format (JPEG, PNG, WebP)."""
    if len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_image_upload(file_storage: FileStorage | None) -> tuple[bytes, str]:
    """
    Validate uploaded image before sending to Cloudinary:
    - MIME type in {image/jpeg, image/png, image/webp}
    - Non-empty and size <= MAX_UPLOAD_MB (default 5MB)
    - Magic bytes match declared MIME type
    Reads bounded bytes into memory (never writes to local disk).
    """
    if file_storage is None or not file_storage.filename:
        raise FileValidationError("No image file provided.")

    declared_mime = (file_storage.mimetype or "").lower().split(";")[0].strip()
    if declared_mime not in Config.ALLOWED_IMAGE_MIME_TYPES:
        raise FileValidationError(
            "Unsupported image format. Only JPG, PNG, and WebP are allowed."
        )

    stream = file_storage.stream
    try:
        stream.seek(0)
    except Exception:
        pass

    max_bytes = Config.MAX_UPLOAD_BYTES
    data = stream.read(max_bytes + 1)

    if not data:
        raise FileValidationError("Uploaded image file is empty.")
    if len(data) > max_bytes:
        raise FileValidationError(
            f"Image exceeds maximum allowed size of {Config.MAX_UPLOAD_MB} MB."
        )

    detected_mime = _detect_image_mime(data)
    if detected_mime != declared_mime:
        raise FileValidationError(
            "File contents do not match declared image MIME type."
        )

    return data, declared_mime


def _check_upstash_rate_limit(key: str, limit: int, window_sec: int) -> tuple[bool, int] | None:
    """
    Increment rate-limit key in Upstash Redis via REST pipeline.
    Returns (allowed, remaining) or None if Upstash is unavailable/unconfigured.
    """
    url = Config.UPSTASH_REDIS_REST_URL
    token = Config.UPSTASH_REDIS_REST_TOKEN
    if not (url and token):
        return None

    try:
        resp = requests.post(
            f"{url}/pipeline",
            headers={"Authorization": f"Bearer {token}"},
            json=[
                ["INCR", key],
                ["EXPIRE", key, window_sec, "NX"],
            ],
            timeout=2,
        )
        if resp.status_code >= 400:
            return None
        results = resp.json()
        current_count = int(results[0]["result"])
        allowed = current_count <= limit
        remaining = max(0, limit - current_count)
        return allowed, remaining
    except Exception:
        logger.warning("Upstash rate-limit check failed; falling back to DB counter.")
        return None


def _check_db_rate_limit(key: str, limit: int, window_sec: int) -> tuple[bool, int]:
    """
    Serverless Postgres atomic UPSERT fallback for rate limiting when Upstash is unset.
    Zero in-memory state.
    """
    db = get_db()
    now = utcnow()
    new_expiry = now + timedelta(seconds=window_sec)

    table = RateLimitCounter.__table__
    stmt = (
        pg_insert(RateLimitCounter)
        .values(key=key, count=1, expires_at=new_expiry)
        .on_conflict_do_update(
            index_elements=["key"],
            set_={
                "count": pg_insert(RateLimitCounter).excluded.count
                if False
                else (
                    # Reset to 1 if expired, else increment atomically
                    table.c.count + 1
                ),
            },
        )
    )
    # Use raw expression with CASE so expired windows reset atomically in one query
    from sqlalchemy import case

    stmt = (
        pg_insert(RateLimitCounter)
        .values(key=key, count=1, expires_at=new_expiry)
        .on_conflict_do_update(
            index_elements=["key"],
            set_={
                "count": case(
                    (table.c.expires_at <= now, 1),
                    else_=table.c.count + 1,
                ),
                "expires_at": case(
                    (table.c.expires_at <= now, new_expiry),
                    else_=table.c.expires_at,
                ),
            },
        )
        .returning(RateLimitCounter.count)
    )
    current_count = db.execute(stmt).scalar_one()
    db.commit()
    allowed = current_count <= limit
    remaining = max(0, limit - current_count)
    return allowed, remaining


def check_rate_limit(key: str, limit: int, window_sec: int = 60) -> tuple[bool, int]:
    """
    Check and increment a distributed rate limit counter.
    Uses Upstash Redis REST first, falling back to Postgres atomic UPSERT.
    """
    upstash_res = _check_upstash_rate_limit(key, limit, window_sec)
    if upstash_res is not None:
        return upstash_res
    try:
        return _check_db_rate_limit(key, limit, window_sec)
    except Exception:
        logger.warning("DB rate-limit check failed; failing open for availability.")
        return True, limit


def rate_limit(
    scope: str,
    limit: int,
    window_sec: int = 60,
    key_func: Callable[[], str] | None = None,
) -> Callable[..., Any]:
    """Decorator enforcing distributed rate limits (no in-memory state)."""
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            identifier = key_func() if key_func else get_client_ip()
            bucket_key = f"rl:{scope}:{identifier}"
            allowed, _ = check_rate_limit(bucket_key, limit=limit, window_sec=window_sec)
            if not allowed:
                return jsonify({
                    "error": "Too many requests. Please wait a moment and try again."
                }), 429
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def record_audit_log(
    user_id: int | None,
    action: str,
    meta: dict[str, Any] | None = None,
) -> None:
    """Append an audit trail entry in the current DB session."""
    db = get_db()
    entry = AuditLog(
        user_id=user_id,
        action=action,
        meta=meta or {},
    )
    db.add(entry)


def validation_error_response(exc: ValidationError):
    """Format Pydantic validation errors cleanly for JSON API consumers."""
    details = [
        {
            "field": ".".join(str(p) for p in err.get("loc", [])),
            "message": err.get("msg", "Invalid value"),
        }
        for err in exc.errors()
    ]
    first_msg = details[0]["message"] if details else "Validation failed."
    return jsonify({"error": first_msg, "details": details}), 400


def compute_round_status(round_obj: Round, now: datetime | None = None) -> str:
    """Determine live round state: 'closed', 'upcoming', or 'open'."""
    now = now or utcnow()
    starts_at = round_obj.starts_at
    ends_at = round_obj.ends_at
    if starts_at.tzinfo is None:
        starts_at = starts_at.replace(tzinfo=timezone.utc)
    if ends_at.tzinfo is None:
        ends_at = ends_at.replace(tzinfo=timezone.utc)

    if not round_obj.is_active or now > ends_at:
        return "closed"
    if now < starts_at:
        return "upcoming"
    return "open"


def serialize_round(round_obj: Round, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    status = compute_round_status(round_obj, now=now)
    ref_url = round_obj.reference_image_url
    return {
        "id": round_obj.id,
        "title": round_obj.title,
        "description": round_obj.description,
        "starts_at": round_obj.starts_at.isoformat(),
        "ends_at": round_obj.ends_at.isoformat(),
        "max_prompt_length": round_obj.max_prompt_length,
        "round_type": round_obj.round_type,
        "reference_image_url": ref_url,
        "reference_image_thumb_url": cloudinary_thumb_url(ref_url),
        "reference_image_full_url": cloudinary_full_url(ref_url),
        "is_active": round_obj.is_active,
        "leaderboard_enabled": round_obj.leaderboard_enabled,
        "status": status,
        "created_at": round_obj.created_at.isoformat(),
    }
