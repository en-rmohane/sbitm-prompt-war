from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from pydantic import ValidationError
from sqlalchemy import select, update

from app.auth import (
    clear_auth_cookies,
    create_access_token,
    generate_csrf_token,
    get_current_user,
    hash_password,
    login_required,
    set_auth_cookies,
    verify_csrf_double_submit,
    verify_password,
)
from app.db import get_db
from app.models import TeamMember, User
from app.schemas import LoginSchema, RegisterSchema
from app.utils import (
    check_rate_limit,
    get_client_ip,
    rate_limit,
    record_audit_log,
    validation_error_response,
)

auth_bp = Blueprint("auth", __name__)


def _serialize_user(user: User) -> dict:
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "phone": user.phone,
        "college": user.college,
        "role": user.role,
        "created_at": user.created_at.isoformat(),
    }


@auth_bp.get("/")
def index_page():
    user = get_current_user()
    if user is None:
        return redirect(url_for("auth.login_page"))
    if user.role == "admin":
        return redirect(url_for("admin.admin_dashboard_page"))
    return redirect(url_for("round.dashboard_page"))


@auth_bp.get("/login")
def login_page():
    user = get_current_user()
    if user is not None:
        return redirect(
            url_for("admin.admin_dashboard_page")
            if user.role == "admin"
            else url_for("round.dashboard_page")
        )
    return render_template("login.html", current_user=None)


@auth_bp.get("/register")
def register_page():
    user = get_current_user()
    if user is not None:
        return redirect(url_for("round.dashboard_page"))
    return render_template("register.html", current_user=None)


@auth_bp.post("/api/auth/register")
def api_register():
    payload = request.get_json(silent=True) or {}
    try:
        data = RegisterSchema.model_validate(payload)
    except ValidationError as exc:
        return validation_error_response(exc)

    db = get_db()
    existing = db.execute(
        select(User).where(User.email == data.email)
    ).scalar_one_or_none()
    if existing is not None:
        return jsonify({"error": "An account with this email already exists."}), 409

    user = User(
        name=data.name,
        email=data.email,
        phone=data.phone,
        college=data.college,
        password_hash=hash_password(data.password),
        role="student",
    )
    db.add(user)
    db.flush()

    # Link any pre-registered team membership rows matching this student's email
    db.execute(
        update(TeamMember)
        .where(TeamMember.email == data.email, TeamMember.user_id.is_(None))
        .values(user_id=user.id)
    )

    record_audit_log(user.id, "auth.register", {"email": user.email, "college": user.college})
    db.commit()
    db.refresh(user)

    token = create_access_token(user)
    csrf_token = generate_csrf_token()
    resp = jsonify({
        "message": "Registration successful.",
        "user": _serialize_user(user),
        "csrf_token": csrf_token,
    })
    set_auth_cookies(resp, token, csrf_token=csrf_token)
    resp.status_code = 201
    return resp


@auth_bp.post("/api/auth/login")
@rate_limit("login_ip", limit=10, window_sec=60)
def api_login():
    payload = request.get_json(silent=True) or {}
    try:
        data = LoginSchema.model_validate(payload)
    except ValidationError as exc:
        return validation_error_response(exc)

    # Secondary rate limit per email (10/min/email) to block distributed brute force
    allowed_email, _ = check_rate_limit(
        f"rl:login_email:{data.email}", limit=10, window_sec=60
    )
    if not allowed_email:
        return jsonify({
            "error": "Too many login attempts for this email. Please wait 1 minute."
        }), 429

    db = get_db()
    user = db.execute(
        select(User).where(User.email == data.email)
    ).scalar_one_or_none()
    if user is None or not verify_password(data.password, user.password_hash):
        return jsonify({"error": "Invalid email or password."}), 401

    record_audit_log(
        user.id,
        "auth.login",
        {"email": user.email, "ip": get_client_ip(), "role": user.role},
    )
    db.commit()

    token = create_access_token(user)
    csrf_token = generate_csrf_token()
    resp = jsonify({
        "message": "Logged in successfully.",
        "user": _serialize_user(user),
        "csrf_token": csrf_token,
    })
    set_auth_cookies(resp, token, csrf_token=csrf_token)
    resp.status_code = 200
    return resp


@auth_bp.post("/api/auth/logout")
def api_logout():
    # If authenticated via cookie, verify double-submit CSRF token
    if request.cookies.get("access_token") and not verify_csrf_double_submit():
        return jsonify({"error": "Invalid or missing CSRF token."}), 403
    resp = jsonify({"message": "Logged out successfully."})
    clear_auth_cookies(resp)
    return resp, 200


@auth_bp.get("/api/auth/me")
@login_required
def api_me():
    user = get_current_user()
    db = get_db()
    membership = db.execute(
        select(TeamMember).where(
            (TeamMember.user_id == user.id) | (TeamMember.email == user.email)
        )
    ).scalar_one_or_none()

    return jsonify({
        "user": _serialize_user(user),
        "team_id": membership.team_id if membership else None,
    }), 200
