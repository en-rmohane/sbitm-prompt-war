from flask import Blueprint, abort, jsonify, make_response, render_template
from sqlalchemy import desc, select
from sqlalchemy.orm import joinedload

from app.auth import get_current_user, login_required
from app.config import Config
from app.db import get_db
from app.models import Round, Submission, Team
from app.routes.team_routes import get_user_team, serialize_team
from app.storage import cloudinary_full_url, cloudinary_thumb_url
from app.utils import compute_round_status, serialize_round, utcnow

round_bp = Blueprint("round", __name__)


def _serialize_submission_brief(sub: Submission | None) -> dict | None:
    if sub is None:
        return None
    return {
        "id": sub.id,
        "round_id": sub.round_id,
        "team_id": sub.team_id,
        "prompt_text": sub.prompt_text,
        "generated_image_url": sub.generated_image_url,
        "generated_image_thumb_url": cloudinary_thumb_url(sub.generated_image_url),
        "generated_image_full_url": cloudinary_full_url(sub.generated_image_url),
        "score": sub.score,
        "created_at": sub.created_at.isoformat(),
        "updated_at": sub.updated_at.isoformat(),
    }


def _build_leaderboard_data() -> list[dict]:
    db = get_db()
    query = (
        select(Submission, Team, Round)
        .join(Team, Submission.team_id == Team.id)
        .join(Round, Submission.round_id == Round.id)
        .where(Team.is_disqualified.is_(False), Submission.score.is_not(None))
    )
    if not Config.LEADERBOARD_ENABLED:
        query = query.where(Round.leaderboard_enabled.is_(True))

    rows = db.execute(query.order_by(desc(Submission.score), Submission.updated_at.asc())).all()
    leaderboard: list[dict] = []
    for sub, team, rnd in rows:
        leaderboard.append({
            "team_name": team.team_name,
            "round_id": rnd.id,
            "round_title": rnd.title,
            "score": sub.score,
            "updated_at": sub.updated_at.isoformat(),
        })
    return leaderboard


@round_bp.get("/dashboard")
@login_required
def dashboard_page():
    user = get_current_user()
    db = get_db()
    now = utcnow()

    team = get_user_team(user)
    rounds = db.execute(
        select(Round).order_by(Round.starts_at.asc(), Round.id.asc())
    ).scalars().all()

    submissions_by_round: dict[int, Submission] = {}
    if team is not None:
        subs = db.execute(
            select(Submission)
            .options(joinedload(Submission.round))
            .where(Submission.team_id == team.id)
            .order_by(Submission.updated_at.desc())
        ).scalars().all()
        submissions_by_round = {s.round_id: s for s in subs}

    round_cards: list[dict] = []
    for r in rounds:
        r_data = serialize_round(r, now=now)
        sub = submissions_by_round.get(r.id)
        if r_data["status"] == "closed":
            ui_status = "Locked"
        elif sub is not None:
            ui_status = "Submitted"
        else:
            ui_status = "Pending"

        r_data["submission"] = _serialize_submission_brief(sub)
        r_data["ui_status"] = ui_status
        round_cards.append(r_data)

    show_leaderboard = Config.LEADERBOARD_ENABLED or any(
        r.leaderboard_enabled for r in rounds
    )
    leaderboard = _build_leaderboard_data() if show_leaderboard else []

    history = [
        {
            "round_title": s.round.title if s.round else f"Round #{s.round_id}",
            "round_id": s.round_id,
            "round_type": s.round.round_type if s.round else "text_only",
            "prompt_preview": (s.prompt_text[:120] + "...") if len(s.prompt_text) > 120 else s.prompt_text,
            "generated_image_thumb_url": cloudinary_thumb_url(s.generated_image_url),
            "generated_image_full_url": cloudinary_full_url(s.generated_image_url),
            "updated_at": s.updated_at.isoformat(),
            "score": s.score,
        }
        for s in submissions_by_round.values()
    ]

    return render_template(
        "dashboard.html",
        current_user=user,
        team=serialize_team(team) if team else None,
        rounds=round_cards,
        history=history,
        show_leaderboard=show_leaderboard,
        leaderboard=leaderboard,
    )


@round_bp.get("/rounds/<int:round_id>")
@login_required
def round_detail_page(round_id: int):
    """
    Round-type routing logic:
    Each round has a distinct `round_type` determining both its UI template and
    the validation/payload rules on `POST /api/submissions`:
      - `text_only`         -> `round_text_only.html` (prompt_text only)
      - `image_to_prompt`   -> `round_image_to_prompt.html` (shows admin reference image + prompt_text)
      - `prompt_with_image` -> `round_prompt_with_image.html` (prompt_text + generated_image file upload)
    """
    user = get_current_user()
    db = get_db()
    round_obj = db.get(Round, round_id)
    if round_obj is None:
        abort(404)

    now = utcnow()
    round_data = serialize_round(round_obj, now=now)
    team = get_user_team(user)

    existing_sub: Submission | None = None
    if team is not None:
        existing_sub = db.execute(
            select(Submission).where(
                Submission.team_id == team.id,
                Submission.round_id == round_obj.id,
            )
        ).scalar_one_or_none()

    round_status = compute_round_status(round_obj, now=now)
    is_locked = round_status != "open" or (team is not None and team.is_disqualified)

    template_map = {
        "text_only": "round_text_only.html",
        "image_to_prompt": "round_image_to_prompt.html",
        "prompt_with_image": "round_prompt_with_image.html",
    }
    template_name = template_map.get(round_obj.round_type, "round_text_only.html")

    return render_template(
        template_name,
        current_user=user,
        team=serialize_team(team) if team else None,
        round=round_data,
        submission=_serialize_submission_brief(existing_sub),
        is_locked=is_locked,
        max_upload_mb=Config.MAX_UPLOAD_MB,
    )


@round_bp.get("/api/rounds")
def api_list_rounds():
    """Public cached rounds list (Cache-Control: public, max-age=10 for Vercel CDN)."""
    db = get_db()
    now = utcnow()
    rounds = db.execute(
        select(Round).order_by(Round.starts_at.asc(), Round.id.asc())
    ).scalars().all()
    resp = make_response(
        jsonify({"rounds": [serialize_round(r, now=now) for r in rounds]}),
        200,
    )
    resp.headers["Cache-Control"] = "public, max-age=10"
    return resp


@round_bp.get("/api/rounds/<int:round_id>")
def api_get_round(round_id: int):
    """Public cached single-round read (includes reference_image_url for image_to_prompt)."""
    db = get_db()
    round_obj = db.get(Round, round_id)
    if round_obj is None:
        return jsonify({"error": "Round not found."}), 404

    resp = make_response(
        jsonify({"round": serialize_round(round_obj, now=utcnow())}),
        200,
    )
    resp.headers["Cache-Control"] = "public, max-age=10"
    return resp


@round_bp.get("/api/leaderboard")
def api_leaderboard():
    """Public cached leaderboard read (Cache-Control: public, max-age=10)."""
    data = _build_leaderboard_data()
    resp = make_response(jsonify({"leaderboard": data}), 200)
    resp.headers["Cache-Control"] = "public, max-age=10"
    return resp
