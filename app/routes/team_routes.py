from flask import Blueprint, jsonify, render_template, request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.auth import get_current_user, login_required
from app.db import get_db
from app.models import Team, TeamMember, User
from app.schemas import TeamCreateSchema, TeamUpdateSchema
from app.utils import record_audit_log, validation_error_response

team_bp = Blueprint("team", __name__)


def get_user_team(user: User) -> Team | None:
    """Fetch the Team a user belongs to (by user_id or email), eager-loading members."""
    db = get_db()
    membership = db.execute(
        select(TeamMember).where(
            (TeamMember.user_id == user.id) | (TeamMember.email == user.email)
        )
    ).scalar_one_or_none()
    if membership is None:
        return None
    return db.execute(
        select(Team)
        .options(joinedload(Team.members))
        .where(Team.id == membership.team_id)
    ).unique().scalar_one_or_none()


def serialize_team(team: Team) -> dict:
    return {
        "id": team.id,
        "team_name": team.team_name,
        "leader_user_id": team.leader_user_id,
        "is_disqualified": team.is_disqualified,
        "created_at": team.created_at.isoformat(),
        "members": [
            {
                "id": m.id,
                "user_id": m.user_id,
                "name": m.name,
                "email": m.email,
                "is_leader": m.is_leader,
            }
            for m in team.members
        ],
    }


@team_bp.get("/team")
@login_required
def team_page():
    user = get_current_user()
    team = get_user_team(user)
    return render_template(
        "team.html",
        current_user=user,
        team=serialize_team(team) if team else None,
    )


@team_bp.post("/api/team/create")
@login_required
def api_team_create():
    user = get_current_user()
    if user.role == "admin":
        return jsonify({"error": "Admins cannot register student teams."}), 403

    payload = request.get_json(silent=True) or {}
    try:
        data = TeamCreateSchema.model_validate(payload)
    except ValidationError as exc:
        return validation_error_response(exc)

    # Check leader doesn't list themselves in additional members
    for member in data.members:
        if member.email == user.email:
            return jsonify({
                "error": "You are automatically added as team leader. Do not add yourself again."
            }), 400

    db = get_db()

    # Enforce one team per student for the leader
    existing_leader_membership = db.execute(
        select(TeamMember).where(
            (TeamMember.user_id == user.id) | (TeamMember.email == user.email)
        )
    ).scalar_one_or_none()
    if existing_leader_membership is not None:
        return jsonify({"error": "You already belong to a team."}), 409

    # Enforce unique team_name (case-insensitive check + DB unique index)
    existing_team = db.execute(
        select(Team).where(Team.team_name.ilike(data.team_name))
    ).scalar_one_or_none()
    if existing_team is not None:
        return jsonify({"error": "Team name is already taken."}), 409

    # Enforce one team per student for all invited members
    member_emails = [m.email for m in data.members]
    if member_emails:
        conflicting = db.execute(
            select(TeamMember).where(TeamMember.email.in_(member_emails))
        ).scalars().all()
        if conflicting:
            conflict_emails = ", ".join(sorted({c.email for c in conflicting}))
            return jsonify({
                "error": f"Member(s) already belong to another team: {conflict_emails}"
            }), 409

    team = Team(team_name=data.team_name, leader_user_id=user.id)
    db.add(team)
    db.flush()

    # Auto-add leader as first member
    db.add(
        TeamMember(
            team_id=team.id,
            user_id=user.id,
            name=user.name,
            email=user.email,
            is_leader=True,
        )
    )

    # Map existing registered users to their TeamMember rows
    users_by_email: dict[str, int] = {}
    if member_emails:
        matched_users = db.execute(
            select(User).where(User.email.in_(member_emails))
        ).scalars().all()
        users_by_email = {u.email: u.id for u in matched_users}

    for member in data.members:
        db.add(
            TeamMember(
                team_id=team.id,
                user_id=users_by_email.get(member.email),
                name=member.name,
                email=member.email,
                is_leader=False,
            )
        )

    record_audit_log(
        user.id,
        "team.create",
        {"team_id": team.id, "team_name": team.team_name, "size": 1 + len(data.members)},
    )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return jsonify({"error": "Team name or membership conflict occurred."}), 409

    team = get_user_team(user)
    return jsonify({"message": "Team created successfully.", "team": serialize_team(team)}), 201


@team_bp.get("/api/team/my")
@login_required
def api_team_my():
    user = get_current_user()
    team = get_user_team(user)
    if team is None:
        return jsonify({"error": "You are not part of any team yet.", "team": None}), 404
    return jsonify({"team": serialize_team(team)}), 200


@team_bp.put("/api/team/update")
@login_required
def api_team_update():
    user = get_current_user()
    team = get_user_team(user)
    if team is None:
        return jsonify({"error": "You do not belong to a team."}), 404
    if team.leader_user_id != user.id:
        return jsonify({"error": "Only the team leader can update team details."}), 403
    if team.is_disqualified:
        return jsonify({"error": "Disqualified teams cannot modify roster."}), 403

    payload = request.get_json(silent=True) or {}
    try:
        data = TeamUpdateSchema.model_validate(payload)
    except ValidationError as exc:
        return validation_error_response(exc)

    db = get_db()

    if data.team_name is not None and data.team_name.lower() != team.team_name.lower():
        dup = db.execute(
            select(Team).where(Team.team_name.ilike(data.team_name), Team.id != team.id)
        ).scalar_one_or_none()
        if dup is not None:
            return jsonify({"error": "Team name is already taken."}), 409
        team.team_name = data.team_name

    if data.members is not None:
        for m in data.members:
            if m.email == user.email:
                return jsonify({
                    "error": "Team leader is already included automatically."
                }), 400

        member_emails = [m.email for m in data.members]
        if member_emails:
            conflicting = db.execute(
                select(TeamMember).where(
                    TeamMember.email.in_(member_emails),
                    TeamMember.team_id != team.id,
                )
            ).scalars().all()
            if conflicting:
                conflict_emails = ", ".join(sorted({c.email for c in conflicting}))
                return jsonify({
                    "error": f"Member(s) already belong to another team: {conflict_emails}"
                }), 409

        # Remove non-leader members and re-insert updated list
        for existing_member in list(team.members):
            if not existing_member.is_leader:
                db.delete(existing_member)
        db.flush()

        users_by_email: dict[str, int] = {}
        if member_emails:
            matched_users = db.execute(
                select(User).where(User.email.in_(member_emails))
            ).scalars().all()
            users_by_email = {u.email: u.id for u in matched_users}

        for m in data.members:
            db.add(
                TeamMember(
                    team_id=team.id,
                    user_id=users_by_email.get(m.email),
                    name=m.name,
                    email=m.email,
                    is_leader=False,
                )
            )

    record_audit_log(user.id, "team.update", {"team_id": team.id})

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return jsonify({"error": "Team update failed due to a conflict."}), 409

    updated_team = get_user_team(user)
    return jsonify({
        "message": "Team updated successfully.",
        "team": serialize_team(updated_team),
    }), 200
