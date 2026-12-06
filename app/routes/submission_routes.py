import logging

from flask import Blueprint, jsonify, request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import joinedload

from app.auth import get_current_user, login_required
from app.db import get_db
from app.models import Round, Submission
from app.routes.team_routes import get_user_team
from app.schemas import SubmissionInputSchema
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
    check_rate_limit,
    compute_round_status,
    rate_limit,
    record_audit_log,
    utcnow,
    validate_image_upload,
    validation_error_response,
)

logger = logging.getLogger(__name__)
submission_bp = Blueprint("submission", __name__)


def _serialize_submission(sub: Submission) -> dict:
    return {
        "id": sub.id,
        "team_id": sub.team_id,
        "round_id": sub.round_id,
        "round_title": sub.round.title if sub.round else None,
        "round_type": sub.round.round_type if sub.round else None,
        "prompt_text": sub.prompt_text,
        "generated_image_url": sub.generated_image_url,
        "generated_image_thumb_url": cloudinary_thumb_url(sub.generated_image_url),
        "generated_image_full_url": cloudinary_full_url(sub.generated_image_url),
        "score": sub.score,
        "submitted_by_user_id": sub.submitted_by_user_id,
        "created_at": sub.created_at.isoformat(),
        "updated_at": sub.updated_at.isoformat(),
    }


@submission_bp.post("/api/submissions")
@login_required
@rate_limit("submission_ip", limit=20, window_sec=60)
def api_submit():
    """
    Create or update (UPSERT) a team's submission for a round.
    Expects multipart/form-data with fields: round_id, prompt_text, [generated_image].
    Validates strictly against round_type and deadline, uploads image to Cloudinary
    (if prompt_with_image), and executes PostgreSQL INSERT ... ON CONFLICT DO UPDATE
    in a single request.
    """
    user = get_current_user()
    if user.role == "admin":
        return jsonify({"error": "Admins cannot submit student entries."}), 403

    team = get_user_team(user)
    if team is None:
        return jsonify({"error": "Create or join a team before submitting."}), 400
    if team.is_disqualified:
        return jsonify({"error": "Your team has been disqualified."}), 403

    # Support multipart/form-data (primary) as well as JSON for text-only rounds
    if request.content_type and "application/json" in request.content_type:
        raw_data = request.get_json(silent=True) or {}
    else:
        raw_data = {
            "round_id": request.form.get("round_id"),
            "prompt_text": request.form.get("prompt_text"),
        }

    try:
        data = SubmissionInputSchema.model_validate(raw_data)
    except ValidationError as exc:
        return validation_error_response(exc)

    db = get_db()
    round_obj = db.get(Round, data.round_id)
    if round_obj is None:
        return jsonify({"error": "Round not found."}), 404

    now = utcnow()
    round_status = compute_round_status(round_obj, now=now)
    if round_status == "upcoming":
        return jsonify({"error": "This round has not started yet."}), 403
    if round_status == "closed":
        return jsonify({"error": "Round is closed or deadline has passed. Submissions are locked."}), 403

    if len(data.prompt_text) > round_obj.max_prompt_length:
        return jsonify({
            "error": f"Prompt exceeds maximum length of {round_obj.max_prompt_length} characters."
        }), 400

    uploaded_file = request.files.get("generated_image")
    has_new_file = bool(uploaded_file and uploaded_file.filename)

    existing_sub = db.execute(
        select(Submission).where(
            Submission.team_id == team.id,
            Submission.round_id == round_obj.id,
        )
    ).scalar_one_or_none()
    old_image_url = existing_sub.generated_image_url if existing_sub else None

    new_image_url: str | None = None
    new_public_id: str | None = None

    # Enforce round_type rules for image uploads
    if round_obj.round_type in ("text_only", "image_to_prompt"):
        if has_new_file:
            return jsonify({
                "error": f"Round type '{round_obj.round_type}' does not accept generated image uploads."
            }), 400
        final_image_url = None
    elif round_obj.round_type == "prompt_with_image":
        if has_new_file:
            # Per-user rate limit on image uploads: max 10 uploads/min/user
            allowed_img, _ = check_rate_limit(
                f"rl:img_upload_user:{user.id}", limit=10, window_sec=60
            )
            if not allowed_img:
                return jsonify({
                    "error": "Image upload rate limit exceeded (max 10/min). Please wait."
                }), 429

            try:
                file_bytes, content_type = validate_image_upload(uploaded_file)
            except FileValidationError as exc:
                return jsonify({"error": str(exc)}), 400

            try:
                upload_result = cloudinary_upload(
                    file_bytes=file_bytes,
                    content_type=content_type,
                    round_id=round_obj.id,
                    prefix=f"team_{team.id}",
                )
            except StorageError as exc:
                return jsonify({"error": str(exc)}), 502

            new_image_url = upload_result["secure_url"]
            new_public_id = upload_result["public_id"]
            final_image_url = new_image_url
        else:
            # Allow editing prompt_text if an image was already uploaded for this round
            if not old_image_url:
                return jsonify({
                    "error": "A generated image (JPG/PNG/WebP) is required for this round."
                }), 400
            final_image_url = old_image_url
    else:
        return jsonify({"error": "Unsupported round type."}), 400

    # Atomic PostgreSQL UPSERT using INSERT ... ON CONFLICT (team_id, round_id) DO UPDATE.
    # Prevents race conditions if multiple teammates submit simultaneously.
    stmt = (
        pg_insert(Submission)
        .values(
            team_id=team.id,
            round_id=round_obj.id,
            prompt_text=data.prompt_text,
            generated_image_url=final_image_url,
            submitted_by_user_id=user.id,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["team_id", "round_id"],
            set_={
                "prompt_text": data.prompt_text,
                "generated_image_url": final_image_url,
                "submitted_by_user_id": user.id,
                "updated_at": now,
            },
        )
        .returning(Submission.id, Submission.created_at, Submission.updated_at)
    )

    try:
        upserted_row = db.execute(stmt).one()
        record_audit_log(
            user.id,
            "submission.upsert",
            {
                "submission_id": upserted_row.id,
                "team_id": team.id,
                "round_id": round_obj.id,
                "round_type": round_obj.round_type,
                "has_image": bool(final_image_url),
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        if new_image_url:
            # Critical rule: if image upload succeeded but DB fails, log loudly & return 500
            logger.error(
                "DB UPSERT failed after Cloudinary upload succeeded! "
                "team_id=%s round_id=%s orphaned_url=%s public_id=%s",
                team.id,
                round_obj.id,
                new_image_url,
                new_public_id,
                exc_info=True,
            )
            if new_public_id:
                cloudinary_delete(new_public_id)
        else:
            logger.exception("DB UPSERT failed for team_id=%s round_id=%s", team.id, round_obj.id)
        return jsonify({"error": "Failed to save submission. Please retry."}), 500

    # Delete replaced Cloudinary asset (best-effort) after DB commit succeeds
    if new_image_url and old_image_url and old_image_url != new_image_url:
        old_public_id = extract_public_id_from_url(old_image_url)
        if old_public_id:
            cloudinary_delete(old_public_id)

    return jsonify({
        "message": f"Submitted! You can edit until {round_obj.ends_at.isoformat()}",
        "submission": {
            "id": upserted_row.id,
            "team_id": team.id,
            "round_id": round_obj.id,
            "prompt_text": data.prompt_text,
            "generated_image_url": final_image_url,
            "generated_image_thumb_url": cloudinary_thumb_url(final_image_url),
            "generated_image_full_url": cloudinary_full_url(final_image_url),
            "created_at": upserted_row.created_at.isoformat(),
            "updated_at": upserted_row.updated_at.isoformat(),
            "ends_at": round_obj.ends_at.isoformat(),
        },
    }), 200


@submission_bp.get("/api/submissions/my")
@login_required
def api_my_submissions():
    user = get_current_user()
    team = get_user_team(user)
    if team is None:
        return jsonify({"submissions": []}), 200

    db = get_db()
    subs = db.execute(
        select(Submission)
        .options(joinedload(Submission.round))
        .where(Submission.team_id == team.id)
        .order_by(Submission.updated_at.desc())
    ).scalars().all()

    return jsonify({"submissions": [_serialize_submission(s) for s in subs]}), 200
