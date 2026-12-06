import csv
import hmac
import io
import logging

from flask import Blueprint, Response, jsonify, redirect, render_template, request, url_for
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.auth import admin_required, get_current_user, hash_password
from app.config import Config
from app.db import get_db, init_db
from app.models import AuditLog, Round, Submission, Team, User
from app.routes.team_routes import serialize_team
from app.schemas import (
    DisqualifySchema,
    RoundCreateSchema,
    RoundUpdateSchema,
    ScoreSubmissionSchema,
)
from app.storage import (
    StorageError,
    cloudinary_delete,
    cloudinary_full_url,
    cloudinary_thumb_url,
    cloudinary_upload,
    extract_public_id_from_url,
)
from app.utils import (
    FileValidationError,
    record_audit_log,
    serialize_round,
    utcnow,
    validate_image_upload,
    validation_error_response,
)

logger = logging.getLogger(__name__)
admin_bp = Blueprint("admin", __name__)


def _serialize_admin_submission(sub: Submission) -> dict:
    return {
        "id": sub.id,
        "team_id": sub.team_id,
        "team_name": sub.team.team_name if sub.team else None,
        "team_disqualified": sub.team.is_disqualified if sub.team else False,
        "round_id": sub.round_id,
        "round_title": sub.round.title if sub.round else None,
        "round_type": sub.round.round_type if sub.round else None,
        "prompt_text": sub.prompt_text,
        "generated_image_url": sub.generated_image_url,
        "generated_image_thumb_url": cloudinary_thumb_url(sub.generated_image_url),
        "generated_image_full_url": cloudinary_full_url(sub.generated_image_url),
        "score": sub.score,
        "submitted_by_user_id": sub.submitted_by_user_id,
        "submitted_by_name": sub.submitted_by.name if sub.submitted_by else None,
        "created_at": sub.created_at.isoformat(),
        "updated_at": sub.updated_at.isoformat(),
    }


@admin_bp.get("/admin/login")
def admin_login_page():
    user = get_current_user()
    if user is not None and user.role == "admin":
        return redirect(url_for("admin.admin_dashboard_page"))
    return render_template("admin_login.html", current_user=user)


@admin_bp.get("/admin")
@admin_bp.get("/admin/dashboard")
@admin_required
def admin_dashboard_page():
    user = get_current_user()
    db = get_db()
    now = utcnow()

    total_users = db.execute(select(func.count(User.id))).scalar_one()
    total_teams = db.execute(select(func.count(Team.id))).scalar_one()
    total_rounds = db.execute(select(func.count(Round.id))).scalar_one()
    total_submissions = db.execute(select(func.count(Submission.id))).scalar_one()

    rounds = db.execute(
        select(Round).order_by(Round.starts_at.asc(), Round.id.asc())
    ).scalars().all()
    recent_logs = db.execute(
        select(AuditLog).order_by(AuditLog.created_at.desc()).limit(15)
    ).scalars().all()

    return render_template(
        "admin_dashboard.html",
        current_user=user,
        stats={
            "total_users": total_users,
            "total_teams": total_teams,
            "total_rounds": total_rounds,
            "total_submissions": total_submissions,
        },
        rounds=[serialize_round(r, now=now) for r in rounds],
        recent_logs=recent_logs,
    )


@admin_bp.get("/admin/rounds")
@admin_required
def admin_rounds_page():
    user = get_current_user()
    db = get_db()
    now = utcnow()
    rounds = db.execute(
        select(Round).order_by(Round.starts_at.asc(), Round.id.asc())
    ).scalars().all()
    return render_template(
        "admin_rounds.html",
        current_user=user,
        rounds=[serialize_round(r, now=now) for r in rounds],
        max_upload_mb=Config.MAX_UPLOAD_MB,
    )


@admin_bp.get("/admin/teams")
@admin_required
def admin_teams_page():
    user = get_current_user()
    db = get_db()
    teams = db.execute(
        select(Team)
        .options(joinedload(Team.members))
        .order_by(Team.created_at.desc())
    ).unique().scalars().all()
    return render_template(
        "admin_teams.html",
        current_user=user,
        teams=[serialize_team(t) for t in teams],
    )


@admin_bp.get("/admin/submissions")
@admin_required
def admin_submissions_page():
    user = get_current_user()
    db = get_db()
    round_id = request.args.get("round_id", type=int)
    team_id = request.args.get("team_id", type=int)

    rounds = db.execute(
        select(Round).order_by(Round.starts_at.asc(), Round.id.asc())
    ).scalars().all()
    teams = db.execute(select(Team).order_by(Team.team_name.asc())).scalars().all()

    query = (
        select(Submission)
        .options(
            joinedload(Submission.team),
            joinedload(Submission.round),
            joinedload(Submission.submitted_by),
        )
        .order_by(Submission.updated_at.desc())
    )
    if round_id:
        query = query.where(Submission.round_id == round_id)
    if team_id:
        query = query.where(Submission.team_id == team_id)

    submissions = db.execute(query).scalars().all()
    return render_template(
        "admin_submissions.html",
        current_user=user,
        rounds=[serialize_round(r) for r in rounds],
        teams=[{"id": t.id, "team_name": t.team_name} for t in teams],
        submissions=[_serialize_admin_submission(s) for s in submissions],
        selected_round_id=round_id,
        selected_team_id=team_id,
    )


@admin_bp.post("/api/admin/rounds")
@admin_required
def api_admin_create_round():
    user = get_current_user()
    payload = request.get_json(silent=True) or {}
    try:
        data = RoundCreateSchema.model_validate(payload)
    except ValidationError as exc:
        return validation_error_response(exc)

    db = get_db()
    round_obj = Round(
        title=data.title,
        description=data.description,
        starts_at=data.starts_at,
        ends_at=data.ends_at,
        max_prompt_length=data.max_prompt_length,
        round_type=data.round_type,
        is_active=data.is_active,
        leaderboard_enabled=data.leaderboard_enabled,
    )
    db.add(round_obj)
    db.flush()
    record_audit_log(
        user.id,
        "admin.round.create",
        {"round_id": round_obj.id, "round_type": round_obj.round_type},
    )
    db.commit()
    db.refresh(round_obj)

    return jsonify({
        "message": "Round created successfully.",
        "round": serialize_round(round_obj),
    }), 201


@admin_bp.put("/api/admin/rounds/<int:round_id>")
@admin_required
def api_admin_update_round(round_id: int):
    user = get_current_user()
    db = get_db()
    round_obj = db.get(Round, round_id)
    if round_obj is None:
        return jsonify({"error": "Round not found."}), 404

    payload = request.get_json(silent=True) or {}
    try:
        data = RoundUpdateSchema.model_validate(payload)
    except ValidationError as exc:
        return validation_error_response(exc)

    new_starts = data.starts_at if data.starts_at is not None else round_obj.starts_at
    new_ends = data.ends_at if data.ends_at is not None else round_obj.ends_at
    if new_ends <= new_starts:
        return jsonify({"error": "ends_at must be strictly after starts_at."}), 400

    if data.title is not None:
        round_obj.title = data.title
    if data.description is not None:
        round_obj.description = data.description
    if data.starts_at is not None:
        round_obj.starts_at = data.starts_at
    if data.ends_at is not None:
        round_obj.ends_at = data.ends_at
    if data.max_prompt_length is not None:
        round_obj.max_prompt_length = data.max_prompt_length
    if data.round_type is not None:
        round_obj.round_type = data.round_type
    if data.is_active is not None:
        round_obj.is_active = data.is_active
    if data.leaderboard_enabled is not None:
        round_obj.leaderboard_enabled = data.leaderboard_enabled

    record_audit_log(
        user.id,
        "admin.round.update",
        {"round_id": round_obj.id, "is_active": round_obj.is_active},
    )
    db.commit()
    db.refresh(round_obj)

    return jsonify({
        "message": "Round updated successfully.",
        "round": serialize_round(round_obj),
    }), 200


@admin_bp.delete("/api/admin/rounds/<int:round_id>")
@admin_required
def api_admin_delete_round(round_id: int):
    user = get_current_user()
    db = get_db()
    round_obj = db.get(Round, round_id)
    if round_obj is None:
        return jsonify({"error": "Round not found."}), 404

    old_ref_url = round_obj.reference_image_url
    db.delete(round_obj)
    record_audit_log(user.id, "admin.round.delete", {"round_id": round_id})
    db.commit()

    if old_ref_url:
        pub_id = extract_public_id_from_url(old_ref_url)
        if pub_id:
            cloudinary_delete(pub_id)

    return jsonify({"message": "Round deleted successfully."}), 200


@admin_bp.post("/api/admin/rounds/<int:round_id>/reference-image")
@admin_required
def api_admin_upload_reference_image(round_id: int):
    """
    Admin-only upload for Round 1 (`image_to_prompt`) reference image.
    Validates MIME + size, uploads to Cloudinary `prompt-war/round-{id}`,
    stores ONLY secure_url in DB, and cleans up any replaced reference image.
    """
    user = get_current_user()
    db = get_db()
    round_obj = db.get(Round, round_id)
    if round_obj is None:
        return jsonify({"error": "Round not found."}), 404

    if round_obj.round_type != "image_to_prompt":
        return jsonify({
            "error": "Reference images are only supported for 'image_to_prompt' rounds."
        }), 400

    uploaded = request.files.get("reference_image") or request.files.get("image")
    try:
        file_bytes, content_type = validate_image_upload(uploaded)
    except FileValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        upload_res = cloudinary_upload(
            file_bytes=file_bytes,
            content_type=content_type,
            round_id=round_obj.id,
            prefix="reference",
        )
    except StorageError as exc:
        return jsonify({"error": str(exc)}), 502

    old_ref_url = round_obj.reference_image_url
    new_ref_url = upload_res["secure_url"]
    new_pub_id = upload_res["public_id"]

    round_obj.reference_image_url = new_ref_url
    record_audit_log(
        user.id,
        "admin.round.reference_image",
        {"round_id": round_obj.id, "reference_image_url": new_ref_url},
    )

    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.error(
            "Failed to save reference_image_url after Cloudinary upload: round_id=%s url=%s",
            round_obj.id,
            new_ref_url,
            exc_info=True,
        )
        cloudinary_delete(new_pub_id)
        return jsonify({"error": "Failed to save reference image URL."}), 500

    if old_ref_url and old_ref_url != new_ref_url:
        old_pub_id = extract_public_id_from_url(old_ref_url)
        if old_pub_id:
            cloudinary_delete(old_pub_id)

    db.refresh(round_obj)
    return jsonify({
        "message": "Reference image uploaded successfully.",
        "round": serialize_round(round_obj),
    }), 200


@admin_bp.get("/api/admin/teams")
@admin_required
def api_admin_teams():
    db = get_db()
    teams = db.execute(
        select(Team)
        .options(joinedload(Team.members))
        .order_by(Team.created_at.desc())
    ).unique().scalars().all()
    return jsonify({"teams": [serialize_team(t) for t in teams]}), 200


@admin_bp.get("/api/admin/submissions/round/<int:round_id>")
@admin_required
def api_admin_round_submissions(round_id: int):
    db = get_db()
    round_obj = db.get(Round, round_id)
    if round_obj is None:
        return jsonify({"error": "Round not found."}), 404

    team_id = request.args.get("team_id", type=int)
    query = (
        select(Submission)
        .options(
            joinedload(Submission.team),
            joinedload(Submission.round),
            joinedload(Submission.submitted_by),
        )
        .where(Submission.round_id == round_id)
        .order_by(Submission.updated_at.desc())
    )
    if team_id:
        query = query.where(Submission.team_id == team_id)

    subs = db.execute(query).scalars().all()
    return jsonify({
        "round": serialize_round(round_obj),
        "submissions": [_serialize_admin_submission(s) for s in subs],
    }), 200


@admin_bp.get("/api/admin/submissions/export.csv")
@admin_required
def api_admin_export_csv():
    db = get_db()
    round_id = request.args.get("round_id", type=int)
    team_id = request.args.get("team_id", type=int)

    query = (
        select(Submission)
        .options(joinedload(Submission.team), joinedload(Submission.round))
        .order_by(Submission.round_id.asc(), Submission.updated_at.asc())
    )
    if round_id:
        query = query.where(Submission.round_id == round_id)
    if team_id:
        query = query.where(Submission.team_id == team_id)

    subs = db.execute(query).scalars().all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["team", "round", "prompt_text", "generated_image_url", "submitted_at"])
    for s in subs:
        writer.writerow([
            s.team.team_name if s.team else f"Team #{s.team_id}",
            s.round.title if s.round else f"Round #{s.round_id}",
            s.prompt_text,
            s.generated_image_url or "",
            s.updated_at.isoformat(),
        ])

    return Response(
        buf.getvalue(),
        status=200,
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="prompt_war_submissions.csv"'
        },
    )


@admin_bp.post("/api/admin/teams/<int:team_id>/disqualify")
@admin_required
def api_admin_disqualify_team(team_id: int):
    user = get_current_user()
    db = get_db()
    team = db.execute(
        select(Team).options(joinedload(Team.members)).where(Team.id == team_id)
    ).unique().scalar_one_or_none()
    if team is None:
        return jsonify({"error": "Team not found."}), 404

    payload = request.get_json(silent=True) or {}
    try:
        data = DisqualifySchema.model_validate(payload)
    except ValidationError as exc:
        return validation_error_response(exc)

    team.is_disqualified = data.is_disqualified
    record_audit_log(
        user.id,
        "admin.team.disqualify" if data.is_disqualified else "admin.team.reinstate",
        {"team_id": team.id, "team_name": team.team_name, "reason": data.reason},
    )
    db.commit()

    action_word = "disqualified" if team.is_disqualified else "reinstated"
    return jsonify({
        "message": f"Team '{team.team_name}' {action_word}.",
        "team": serialize_team(team),
    }), 200


@admin_bp.post("/api/admin/submissions/<int:submission_id>/score")
@admin_required
def api_admin_score_submission(submission_id: int):
    user = get_current_user()
    db = get_db()
    sub = db.get(Submission, submission_id)
    if sub is None:
        return jsonify({"error": "Submission not found."}), 404

    payload = request.get_json(silent=True) or {}
    try:
        data = ScoreSubmissionSchema.model_validate(payload)
    except ValidationError as exc:
        return validation_error_response(exc)

    sub.score = data.score
    record_audit_log(
        user.id,
        "admin.submission.score",
        {"submission_id": sub.id, "score": data.score},
    )
    db.commit()
    return jsonify({"message": "Score saved.", "score": sub.score}), 200


@admin_bp.post("/api/admin/seed")
def api_admin_one_time_seed():
    """
    Optional protected one-time bootstrap endpoint (alternative to running seed_admin.py).
    Disabled unless ADMIN_SEED_KEY env var is explicitly set and supplied via
    header `X-Admin-Seed-Key`.
    """
    expected_key = Config.ADMIN_SEED_KEY
    supplied_key = request.headers.get("X-Admin-Seed-Key", "")
    if not expected_key or not hmac.compare_digest(expected_key, supplied_key):
        return jsonify({"error": "Forbidden."}), 403

    if not Config.ADMIN_PASSWORD:
        return jsonify({"error": "ADMIN_PASSWORD env var is not configured."}), 500

    init_db()
    db = get_db()
    existing = db.execute(
        select(User).where(User.email == Config.ADMIN_EMAIL.strip().lower())
    ).scalar_one_or_none()
    if existing is not None:
        return jsonify({"message": "Admin already seeded.", "email": existing.email}), 200

    admin = User(
        name=Config.ADMIN_NAME,
        email=Config.ADMIN_EMAIL.strip().lower(),
        phone="0000000000",
        college="Host Institution",
        password_hash=hash_password(Config.ADMIN_PASSWORD),
        role="admin",
    )
    db.add(admin)
    db.commit()
    return jsonify({"message": "Admin seeded successfully.", "email": admin.email}), 201
