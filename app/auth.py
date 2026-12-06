from datetime import datetime, timedelta, timezone
from functools import wraps
import hmac
import secrets
from typing import Any, Callable

import bcrypt
import jwt
from flask import Response, g, jsonify, redirect, request, url_for

from app.config import Config
from app.db import get_db
from app.models import User


def hash_password(plain_password: str) -> str:
    """Hash password with bcrypt using cost factor 12."""
    salt = bcrypt.gensalt(rounds=12)
    hashed = bcrypt.hashpw(plain_password.encode("utf-8"), salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify password against stored bcrypt hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            password_hash.encode("utf-8"),
        )
    except ValueError:
        return False


def create_access_token(user: User) -> str:
    """Mint a signed HS256 JWT (24h default expiry) for stateless authentication."""
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(user.id),
        "email": user.email,
        "role": user.role,
        "name": user.name,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=Config.JWT_EXPIRY_HOURS)).timestamp()),
    }
    return jwt.encode(payload, Config.JWT_SECRET, algorithm=Config.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any] | None:
    """Decode and verify an HS256 JWT; returns None if invalid or expired."""
    try:
        return jwt.decode(
            token,
            Config.JWT_SECRET,
            algorithms=[Config.JWT_ALGORITHM],
        )
    except jwt.PyJWTError:
        return None


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def set_auth_cookies(
    response: Response,
    access_token: str,
    csrf_token: str | None = None,
) -> str:
    """
    Set JWT in HttpOnly + Secure + SameSite=Lax cookie (no Flask session),
    plus a readable double-submit csrf_token cookie for mutating requests.
    """
    max_age = Config.JWT_EXPIRY_HOURS * 3600
    response.set_cookie(
        key=Config.COOKIE_NAME,
        value=access_token,
        max_age=max_age,
        httponly=True,
        secure=Config.COOKIE_SECURE,
        samesite=Config.COOKIE_SAMESITE,
        path="/",
    )
    csrf_val = csrf_token or generate_csrf_token()
    response.set_cookie(
        key=Config.CSRF_COOKIE_NAME,
        value=csrf_val,
        max_age=max_age,
        httponly=False,
        secure=Config.COOKIE_SECURE,
        samesite=Config.COOKIE_SAMESITE,
        path="/",
    )
    return csrf_val


def clear_auth_cookies(response: Response) -> None:
    """Clear JWT and CSRF cookies on logout."""
    response.delete_cookie(
        key=Config.COOKIE_NAME,
        path="/",
        secure=Config.COOKIE_SECURE,
        samesite=Config.COOKIE_SAMESITE,
    )
    response.delete_cookie(
        key=Config.CSRF_COOKIE_NAME,
        path="/",
        secure=Config.COOKIE_SECURE,
        samesite=Config.COOKIE_SAMESITE,
    )


def _extract_token_from_request() -> tuple[str | None, bool]:
    """
    Read JWT from HttpOnly cookie first, or Authorization: Bearer header.
    Returns (token, used_cookie).
    """
    cookie_token = request.cookies.get(Config.COOKIE_NAME)
    if cookie_token:
        return cookie_token, True
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[len("Bearer "):].strip(), False
    return None, False


def verify_csrf_double_submit() -> bool:
    """
    Enforce double-submit CSRF check on cookie-authenticated mutating requests:
    `csrf_token` cookie must match `X-CSRF-Token` header (or `csrf_token` form field).
    """
    cookie_csrf = request.cookies.get(Config.CSRF_COOKIE_NAME, "")
    header_csrf = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token")
        or ""
    )
    if not cookie_csrf or not header_csrf:
        return False
    return hmac.compare_digest(cookie_csrf, header_csrf)


def get_current_user() -> User | None:
    """Load current authenticated User from JWT onto request-scoped `g`."""
    if hasattr(g, "current_user"):
        return g.current_user

    token, used_cookie = _extract_token_from_request()
    g.auth_used_cookie = used_cookie
    if not token:
        g.current_user = None
        return None

    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        g.current_user = None
        return None

    try:
        user_id = int(payload["sub"])
    except (TypeError, ValueError):
        g.current_user = None
        return None

    db = get_db()
    user = db.get(User, user_id)
    g.current_user = user
    return user


def _is_api_request() -> bool:
    return request.path.startswith("/api/")


def login_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Require valid JWT authentication (and CSRF check on cookie-based mutations)."""
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        user = get_current_user()
        if user is None:
            if _is_api_request():
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("auth.login_page"))

        if (
            getattr(g, "auth_used_cookie", False)
            and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and not verify_csrf_double_submit()
        ):
            return jsonify({"error": "Invalid or missing CSRF token."}), 403

        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Require valid JWT authentication AND role == 'admin'."""
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        user = get_current_user()
        if user is None:
            if _is_api_request():
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("admin.admin_login_page"))

        if user.role != "admin":
            if _is_api_request():
                return jsonify({"error": "Admin privileges required."}), 403
            return redirect(url_for("round.dashboard_page"))

        if (
            getattr(g, "auth_used_cookie", False)
            and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and not verify_csrf_double_submit()
        ):
            return jsonify({"error": "Invalid or missing CSRF token."}), 403

        return fn(*args, **kwargs)

    return wrapper
